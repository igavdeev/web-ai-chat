"""Инструмент export_txt — сохранение обычного текста как .txt."""

from docgen.config import GEN_DIR, MAX_TXT_CHARS
from docgen.mcp import mcp
from docgen.storage import _check_text, _resolve_name, _result


@mcp.tool()
def export_txt(filename: str, content: str) -> str:
    """Сохранить обычный текст как файл .txt (кодировка UTF-8) и вернуть имя
    файла, размер и ссылку для скачивания.

    filename — латинское имя файла, например soobshhenie.txt; content — полный
    текст файла.
    """
    _check_text(content, MAX_TXT_CHARS, "Текст")
    name = _resolve_name(filename, ".txt")
    path = GEN_DIR / name
    path.write_text(content, encoding="utf-8")
    return _result(path, "создан")
