"""Настройки docgen: переменные окружения, лимиты объёма, общее логирование."""

import logging
import os
import re
from pathlib import Path

GEN_DIR = Path(os.environ.get("DOCGEN_GEN_DIR", "/gen"))
SIGNING_KEY = os.environ.get("DOCGEN_SIGNING_KEY", "")
PUBLIC_BASE_URL = os.environ.get("DOCGEN_PUBLIC_BASE_URL", "https://192.168.10.10")
LINK_TTL_SECONDS = int(os.environ.get("DOCGEN_LINK_TTL_SECONDS", "86400"))
MAX_AGE_SECONDS = float(os.environ.get("DOCGEN_MAX_AGE_SECONDS", "86400"))
CLEANUP_INTERVAL_SECONDS = int(os.environ.get("DOCGEN_CLEANUP_INTERVAL_SECONDS", "3600"))

# Имя файла: латиница/цифры/точка/дефис/подчёркивание, без элементов пути
# (защита от path traversal и подозрительных имён).
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

log = logging.getLogger("docgen")

if not SIGNING_KEY:
    raise RuntimeError("DOCGEN_SIGNING_KEY не задан — отказ запуска (см. .env.example)")

# --- Генерация и правка документов: ограничения объёма (этапы 19, 34) ---
# Жёсткие пределы защитывают песочницу от огромных файлов и подборок в
# аргументах инструментов; содержательные ошибки возвращаются модели текстом
# (MCP isError), чтобы она могла сократить данные и повторить вызов.

MAX_PARAGRAPHS = 2000  # абзацев в docx/pdf
MAX_PARAGRAPH_CHARS = 20000  # знаков в одном абзаце
MAX_TABLE_ROWS = 500  # строк в таблице docx/pdf
MAX_TABLE_COLS = 30  # колонок в таблице docx/pdf
MAX_CELL_CHARS = 2000  # знаков в одной ячейке
MAX_SHEETS = 10  # листов в xlsx
MAX_ROWS_PER_SHEET = 10000  # строк данных на лист xlsx
MAX_SLIDES = 50  # слайдов в pptx
MAX_BULLETS = 30  # пунктов тела на слайд pptx
MAX_TXT_CHARS = 2000000  # знаков в export_txt (~2 МБ UTF-8)
MAX_INPUT_BYTES = 10 * 1024 * 1024  # входной файл правки (этап 34): как загрузка OWUI
MAX_REPLACEMENTS = 100  # пар «найти/заменить» на один вызов правки
MAX_CELL_EDITS = 1000  # ячеек на один вызов правки xlsx
