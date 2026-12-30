"""Подписанные ссылки скачивания и периодическая автоочистка /gen."""

import asyncio
import base64
import hashlib
import hmac
import time

from docgen.config import (
    CLEANUP_INTERVAL_SECONDS,
    GEN_DIR,
    LINK_TTL_SECONDS,
    MAX_AGE_SECONDS,
    PUBLIC_BASE_URL,
    SIGNING_KEY,
    log,
)


def validate_signing_key() -> None:
    """Проверка ключа подписи на старте (C2: ошибка конфигурации — отказ запуска).

    В отличие от загрузки моделей (деградация в 503 через servicekit), без
    ключа подписи сервис неработоспособен по смыслу: ссылки нельзя ни
    выпустить, ни проверить. Вызывается из lifespan до всего остального —
    fail-fast: контейнер не стартует, причина видна в логах.
    """
    if not SIGNING_KEY:
        raise RuntimeError("DOCGEN_SIGNING_KEY не задан — отказ запуска (см. .env.example)")


def make_token(filename: str, exp: int) -> str:
    """Токен ссылки скачивания: HMAC-SHA256("<файл>|<exp>"), base64url без выравнивания."""
    digest = hmac.new(SIGNING_KEY.encode(), f"{filename}|{exp}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def make_link(filename: str, ttl_seconds: int | None = None) -> str:
    """Полная ссылка скачивания с временем жизни (TTL); используется инструментами."""
    exp = int(time.time()) + (LINK_TTL_SECONDS if ttl_seconds is None else ttl_seconds)
    return f"{PUBLIC_BASE_URL.rstrip('/')}/gen/{filename}?exp={exp}&token={make_token(filename, exp)}"


async def _cleanup_loop() -> None:
    """Периодически удаляет из /gen файлы старше MAX_AGE_SECONDS."""
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        try:
            cutoff = time.time() - MAX_AGE_SECONDS
            removed = 0
            for path in GEN_DIR.iterdir():
                try:
                    if path.is_file() and path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
                except OSError:
                    continue
            if removed:
                log.info("Автоочистка: удалено %d старых файлов из %s", removed, GEN_DIR)
        except asyncio.CancelledError:
            raise
        except Exception:  # очистка не должна ронять сервис
            log.exception("Ошибка автоочистки")
