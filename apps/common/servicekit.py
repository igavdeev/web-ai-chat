"""Общий каркас сервисов (план улучшений C2): lifespan + флаг готовности + health.

Три локальных сервиса (docgen, tts, whisper) решают одну задачу — на старте
загрузить модель или проверить конфигурацию, отвечать на /health и обслуживать
запросы. Модуль объединяет каркас, чтобы скелеты не разъезжались:

- ``ServiceState`` — типизированное состояние: флаг готовности, текст ошибки
  загрузки и загруженная модель (вместо dict со строковыми ключами — D3);
- ``load_on_startup`` — lifespan-обёртка: успех загрузки отмечает готовность,
  ошибка запоминается в ``state.error`` — процесс жив, /health отвечает 503
  с причиной (деградация вместо падения; раньше отсутствующая модель tts
  роняла старт RuntimeError'ом, whisper — ловил ошибку сам);
- ``health_response`` — единый ответ /health: 200 ``{"status": "ok", ...}``
  когда сервис готов, иначе 503 ``{"status": "unavailable", "error": ...}``;
- ``background`` — фоновая задача с гарантированной отменой при остановке.

Исключение из правила деградации — ошибка конфигурации: отсутствие ключа
подписи docgen делает сервис бессмысленным, поэтому проверяется с отказом
запуска (``docgen.security.validate_signing_key`` вызывается из lifespan до
всего остального), а не переводом в состояние 503.
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from fastapi.responses import JSONResponse

log = logging.getLogger("servicekit")


@dataclass
class ServiceState:
    """Состояние сервиса: готовность, ошибка загрузки, загруженная модель."""

    ready: bool = False
    error: str = ""
    model: Any = None


def health_response(state: ServiceState | None = None, **extra: Any) -> JSONResponse:
    """Ответ /health: 200 ``{"status": "ok", ...extra}``, когда сервис готов
    (``state=None`` — сервисы без загружаемой модели), иначе 503 с причиной.
    """
    if state is not None and not state.ready:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "error": state.error or "loading"},
        )
    return JSONResponse(status_code=200, content={"status": "ok", **extra})


@asynccontextmanager
async def load_on_startup(
    state: ServiceState,
    load: Callable[[], Any],
    what: str = "модель",
    logger: logging.Logger | None = None,
):
    """Lifespan-загрузка: вызывает ``load()`` на старте сервиса.

    Успех: ``state.model = load()``, ``state.ready = True``. Ошибка:
    ``state.error = str(exc)`` — процесс не падает, /health и эндпоинты
    модели отвечают 503 с причиной (деградация). Широкий ``except``
    осознанный: любая ошибка загрузки (нет файла, нехватка памяти, битые
    веса) не должна ронять сервис — причина видна в /health и в логах.
    """
    logger = logger or log
    try:
        state.model = load()
        state.ready = True
        logger.info("%s: загружено", what)
    except Exception as exc:
        state.error = str(exc)
        logger.exception("%s: ошибка загрузки", what)
    yield


@asynccontextmanager
async def background(coro: Coroutine[Any, Any, Any]):
    """Фоновая задача asyncio с гарантированной отменой при выходе из lifespan."""
    task = asyncio.create_task(coro)
    try:
        yield task
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
