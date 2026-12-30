"""Инструмент проверки живости сервиса (этап 18)."""

import time

from docgen.mcp import mcp


@mcp.tool()
def gen_ping() -> str:
    """Проверка живости сервиса docgen: возвращает 'pong' и текущее время сервера."""
    return f"pong {int(time.time())}"
