"""HTTP-обвязка docgen: /health, отдача файлов /gen/<имя> и монтирование MCP.

Здесь же собираются все инструменты: импорт generators/ и editors/
регистрирует их в MCP-сервере до создания HTTP-приложения.
"""

import hmac
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from mcp.server.transport_security import TransportSecuritySettings
from servicekit import background, health_response

from docgen import editors, generators  # noqa: F401  (регистрация инструментов MCP)
from docgen.config import GEN_DIR, SAFE_NAME_RE
from docgen.mcp import mcp
from docgen.security import _cleanup_loop, make_token, validate_signing_key

# Защита от DNS rebinding (OWUI подключается с Host: docgen:8090; с хоста —
# 127.0.0.1:8090 / localhost:8090). Сервис не доступен браузерам: только
# loopback и внутренняя сеть ai; Caddy маршрутизирует лишь /gen/*, не /mcp.
_transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["docgen:8090", "127.0.0.1:8090", "localhost:8090", "[::1]:8090"],
    allowed_origins=["http://127.0.0.1:8090", "http://localhost:8090"],
)

# Эндпоинт MCP доступен точно по пути /mcp — без перенаправлений на /mcp/
# (redirect_slashes в Starlette отдал бы 307, а MCP-клиенты его не следуют).
mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    transport_security=_transport_security,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ключ подписи — ошибка конфигурации: отказ запуска, а не деградация (C2).
    validate_signing_key()
    # Примонтированные Starlette-подприложения сами lifespan-событий не
    # получают: task group менеджера сессий (streamable HTTP) запускается из
    # lifespan родительского приложения. Автоочистка — фоновая задача с
    # гарантированной отменой (servicekit.background).
    async with mcp_app.router.lifespan_context(mcp_app), background(_cleanup_loop()):
        yield


app = FastAPI(title="docgen", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.get("/health")
def health():
    """Healthcheck для docker-compose и внешнего наблюдения.

    У docgen нет загружаемой модели — состояние всегда готово, поэтому
    health_response без state (единый формат каркаса, C2).
    """
    return health_response()


@app.get("/gen/{filename}")
def download_gen_file(filename: str, exp: str = "", token: str = ""):
    """Отдача сгенерированного файла: только с валидным токеном и не истёкшим exp.

    Любой сбой (нет/неверен/истёк токен, нет файла) — 403, чтобы не раскрывать
    сам факт существования файла.
    """
    if not SAFE_NAME_RE.fullmatch(filename):
        raise HTTPException(status_code=403, detail="Недопустимое имя файла")
    try:
        exp_int = int(exp)
    except ValueError:
        raise HTTPException(status_code=403, detail="Некорректная ссылка") from None
    if not token or not hmac.compare_digest(make_token(filename, exp_int), token):
        raise HTTPException(status_code=403, detail="Неверный токен")
    if exp_int < time.time():
        raise HTTPException(status_code=403, detail="Срок ссылки истёк")
    path = (GEN_DIR / filename).resolve()
    if not path.is_relative_to(GEN_DIR.resolve()) or not path.is_file():
        raise HTTPException(status_code=403, detail="Файл не найден")
    return FileResponse(
        path,
        filename=filename,
        media_type="application/octet-stream",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# Монтирование в самом конце: корневой Mount перехватывает всё, что не совпало
# с маршрутами выше (эндпоинт MCP по пути /mcp).
app.mount("/", mcp_app)
