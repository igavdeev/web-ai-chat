"""Файлы в /gen: выбор имени, проверки объёма, входные данные правки, итоговый ответ.

Здесь же — единый построитель итогового ответа инструмента (D2 плана
улучшений): раньше его дублировали _write_and_link (создание) и _edit_result
(правка); теперь один _result с глаголом и необязательной сводкой операций.
"""

import base64
import binascii
import os
import re
from pathlib import Path

from docgen.config import (
    GEN_DIR,
    LINK_TTL_SECONDS,
    MAX_CELL_CHARS,
    MAX_INPUT_BYTES,
    MAX_TABLE_COLS,
    MAX_TABLE_ROWS,
    SAFE_NAME_RE,
)
from docgen.security import make_link


def _resolve_name(requested: str, ext: str) -> str:
    """Имя файла в /gen: модель может передать кириллицу или мусор — тогда
    используется заменное имя; расширение приводится к ext; при пересечении
    с существующим файлом добавляется суффикс -2, -3, ... (старые ссылки не
    должны начать отдавать новый файл).

    Выбор имени атомарен: файл резервируется через O_CREAT|O_EXCL, поэтому два
    одновременных вызова с одинаковым именем получают разные имена и не
    перезаписывают друг друга. Зарезервированный файл затем перезаписывается
    инструментом; если генерация упала — в /gen остаётся пустая заглушка, её
    удалит периодическая автоочистка."""
    name = (requested or "").strip()
    if not SAFE_NAME_RE.fullmatch(name):
        name = ""
    stem, dot, dot_ext = name.rpartition(".")
    if not dot or ("." + dot_ext).lower() != ext:
        stem = stem or "document"
    candidate = f"{stem}{ext}"
    counter = 2
    while True:
        path = GEN_DIR / candidate
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            candidate = f"{stem}-{counter}{ext}"
            counter += 1
            if counter > 1000:
                raise ValueError("Слишком много файлов с таким именем — укажите другое имя") from None
            continue
        os.close(fd)
        return candidate


def _check_text(value: str, limit: int, what: str) -> str:
    if len(value) > limit:
        raise ValueError(f"{what}: строка длиннее {limit} знаков — сократите входные данные")
    return value


def _check_table(headers: list[str], rows: list[list[str]]) -> None:
    if len(headers) > MAX_TABLE_COLS:
        raise ValueError(f"Заголовков больше {MAX_TABLE_COLS} — сократите таблицу")
    if len(rows) > MAX_TABLE_ROWS:
        raise ValueError(f"Строк больше {MAX_TABLE_ROWS} — сократите таблицу")
    for row in rows:
        if len(row) > MAX_TABLE_COLS:
            raise ValueError(f"Строка длиннее {MAX_TABLE_COLS} колонок — сократите таблицу")
        for cell in row:
            if len(str(cell)) > MAX_CELL_CHARS:
                raise ValueError(f"Ячейка длиннее {MAX_CELL_CHARS} знаков — сократите данные")
    for header in headers:
        if len(str(header)) > MAX_CELL_CHARS:
            raise ValueError(f"Заголовок длиннее {MAX_CELL_CHARS} знаков — сократите данные")


def _cell_value(value: str):
    """Числовые строки — числами (иначе в Excel они текст); ведущие нули и
    числа длиннее 15 цифр (потеря точности Excel) остаются строками."""
    s = value.strip()
    if re.fullmatch(r"-?\d+", s):
        digits = s.lstrip("-")
        if (digits.startswith("0") and len(digits) > 1) or len(digits) > 15:
            return value
        return int(s)
    if re.fullmatch(r"-?\d+[.,]\d+", s):
        normalized = s.replace(",", ".")
        if len(normalized.replace(".", "").lstrip("-")) <= 15:
            return float(normalized)
    return value


def _load_source(source_file: str | None, content_base64: str | None, ext: str) -> bytes:
    """Входные данные правки (этап 34): ровно один источник — имя файла в /gen
    (расширение должно совпадать с ext) либо base64-строка (до MAX_INPUT_BYTES)."""
    if bool(source_file) == bool(content_base64):
        raise ValueError("Нужен ровно один источник: source_file (имя файла в /gen) или content_base64")
    if source_file:
        name = source_file.strip()
        if not SAFE_NAME_RE.fullmatch(name):
            raise ValueError("Недопустимое имя файла-источника")
        _, _, dot_ext = name.rpartition(".")
        if ("." + dot_ext).lower() != ext:
            raise ValueError(f"Файл-источник должен иметь расширение {ext}")
        path = GEN_DIR / name
        if not path.is_file():
            raise ValueError(f"Файл-источник не найден в /gen: {name}")
        return path.read_bytes()
    if len(content_base64) > MAX_INPUT_BYTES * 2:
        raise ValueError(f"Файл больше {MAX_INPUT_BYTES // (1024 * 1024)} МБ — сократите входные данные")
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Некорректная base64-строка файла") from None
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"Файл больше {MAX_INPUT_BYTES // (1024 * 1024)} МБ — сократите входные данные")
    return data


def _edit_output_name(filename: str | None, source_file: str | None, ext: str) -> str:
    """Имя результата правки: переданное filename либо производное от источника
    (суффикс -edited); коллизии в /gen разбирает _resolve_name."""
    if (filename or "").strip():
        return _resolve_name(filename, ext)
    stem = source_file.rpartition(".")[0] if source_file else ""
    stem = f"{stem}-edited" if stem else "document-edited"
    return _resolve_name(f"{stem}{ext}", ext)


def _result(path: Path, verb: str, summary: str = "") -> str:
    """Итоговый ответ инструмента: сводка операций (если есть), имя файла,
    размер и подписанная ссылка на скачивание."""
    size = path.stat().st_size
    hours = max(1, LINK_TTL_SECONDS // 3600)
    head = f"{summary} " if summary else ""
    return (
        f"{head}Файл {path.name} {verb} ({size} байт). "
        f"Ссылка для скачивания (действует {hours} ч.): {make_link(path.name)}"
    )
