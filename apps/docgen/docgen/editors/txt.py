"""Инструмент edit_txt — правка обычного текстового файла (.txt)."""

from docgen.config import GEN_DIR, MAX_TXT_CHARS
from docgen.editors.common import _check_replacements
from docgen.mcp import mcp
from docgen.models import Replacement
from docgen.storage import _check_text, _edit_output_name, _load_source, _result


@mcp.tool()
def edit_txt(
    source_file: str | None = None,
    content_base64: str | None = None,
    filename: str | None = None,
    replacements: list[Replacement] | None = None,
    append: str | None = None,
) -> str:
    """Правка обычного текстового файла (.txt): замена текста и дописывание в
    конец; результат всегда в UTF-8 (устаревшие кодировки CP1251/KOI8-R
    перекодируются). Вернуть сводку, имя файла, размер и ссылку для скачивания.

    Источник и filename — как в edit_docx; replacements — список пар
    «найти/заменить» (учёт регистровый, все вхождения); append — текст,
    добавляемый в конец файла. Нужна хотя бы одна операция.
    """
    replacements = _check_replacements(replacements)
    if not replacements and append is None:
        raise ValueError("Не заданы операции: replacements, append")
    data = _load_source(source_file, content_base64, ".txt")
    text = None
    for encoding in ("utf-8", "cp1251", "koi8-r"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Не удалось определить кодировку файла (поддерживаются UTF-8, CP1251, KOI8-R)")
    parts: list[str] = []
    for item in replacements:
        count = text.count(item.old)
        text = text.replace(item.old, item.new)
        parts.append(f"«{item.old}» → «{item.new}»: {count}")
        if count == 0:
            parts[-1] += " (вхождений не найдено)"
    if append is not None:
        _check_text(append, MAX_TXT_CHARS, "Дописываемый текст")
        text += append
        parts.append("текст дописан в конец")
    _check_text(text, MAX_TXT_CHARS, "Результат")
    name = _edit_output_name(filename, source_file, ".txt")
    path = GEN_DIR / name
    path.write_text(text, encoding="utf-8")
    return _result(path, "сохранён", "; ".join(parts) + ".")
