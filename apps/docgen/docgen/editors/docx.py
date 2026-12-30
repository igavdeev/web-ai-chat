"""Инструмент edit_docx — правка документа Word (.docx)."""

import io
import re

from docgen.config import GEN_DIR, MAX_PARAGRAPH_CHARS
from docgen.editors.common import _check_replacements, _replace_in_paragraph
from docgen.mcp import mcp
from docgen.models import Replacement
from docgen.storage import _check_text, _edit_output_name, _load_source, _result


def _replace_in_tables(table, old: str, new: str) -> int:
    """Замена во всех ячейках таблицы (рекурсивно — во вложенных таблицах)."""
    count = 0
    for row in table.rows:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                count += _replace_in_paragraph(paragraph, old, new)
            for nested in cell.tables:
                count += _replace_in_tables(nested, old, new)
    return count


def _iter_section_headers_footers(section):
    """Не-унаследованные колонтитулы секции (default/first/even)."""
    for header in (section.header, section.first_page_header, section.even_page_header):
        if not header.is_linked_to_previous:
            yield from header.paragraphs
    for footer in (section.footer, section.first_page_footer, section.even_page_footer):
        if not footer.is_linked_to_previous:
            yield from footer.paragraphs


@mcp.tool()
def edit_docx(
    source_file: str | None = None,
    content_base64: str | None = None,
    filename: str | None = None,
    replacements: list[Replacement] | None = None,
    add_paragraph: str | None = None,
    set_language: str | None = None,
) -> str:
    """Правка существующего документа Word (.docx): замена текста, добавление
    абзаца, установка языка документа. Вернуть сводку, имя файла, размер и
    ссылку для скачивания.

    Источник — ровно один: source_file (имя файла в /gen, например ранее
    созданный create_docx) либо content_base64 (весь файл в base64, до 10 МБ).
    filename — имя результата (не передано — исходное имя с суффиксом -edited).
    replacements — список пар «найти/заменить» (учёт регистровый, все вхождения;
    применяется к абзацам, таблицам, колонтитулам; если строка разбита между
    run-ами, форматирование правленого абзаца сливается в первый run).
    add_paragraph — абзац, добавляемый в конец документа.
    set_language — код языка BCP-47 (например ru-RU; пишется в settings.xml
    документа как w:themeFontLang). Нужна хотя бы одна операция.
    """
    replacements = _check_replacements(replacements)
    if not replacements and not (add_paragraph or "").strip() and not (set_language or "").strip():
        raise ValueError("Не заданы операции: replacements, add_paragraph, set_language")
    data = _load_source(source_file, content_base64, ".docx")

    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    doc = Document(io.BytesIO(data))
    parts: list[str] = []
    if replacements:
        total = 0
        for item in replacements:
            count = 0
            for paragraph in doc.paragraphs:
                count += _replace_in_paragraph(paragraph, item.old, item.new)
            for table in doc.tables:
                count += _replace_in_tables(table, item.old, item.new)
            for section in doc.sections:
                for paragraph in _iter_section_headers_footers(section):
                    count += _replace_in_paragraph(paragraph, item.old, item.new)
            total += count
            parts.append(f"«{item.old}» → «{item.new}»: {count}")
        if total == 0:
            parts.append("вхождений не найдено")
    if (add_paragraph or "").strip():
        _check_text(add_paragraph, MAX_PARAGRAPH_CHARS, "Абзац")
        doc.add_paragraph(add_paragraph)
        parts.append("абзац добавлен")
    if (set_language or "").strip():
        language = set_language.strip()
        if not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z]{2,4})?", language):
            raise ValueError("Некорректный код языка (пример: ru-RU)")
        settings = doc.settings.element
        language_el = settings.find(qn("w:themeFontLang"))
        if language_el is None:
            language_el = OxmlElement("w:themeFontLang")
            settings.append(language_el)
        language_el.set(qn("w:val"), language)
        parts.append(f"язык: {language}")
    name = _edit_output_name(filename, source_file, ".docx")
    path = GEN_DIR / name
    doc.save(path)
    return _result(path, "сохранён", "; ".join(parts) + ".")
