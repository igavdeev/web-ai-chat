"""Инструмент create_docx — создание документа Word (.docx)."""

from docgen.config import GEN_DIR, MAX_PARAGRAPH_CHARS, MAX_PARAGRAPHS
from docgen.mcp import mcp
from docgen.storage import _check_table, _check_text, _resolve_name, _result


@mcp.tool()
def create_docx(
    filename: str,
    title: str,
    paragraphs: list[str] | None = None,
    table_headers: list[str] | None = None,
    table_rows: list[list[str]] | None = None,
) -> str:
    """Создать документ Word (.docx): заголовок, абзацы текста и необязательную
    таблицу. Вернуть имя файла, размер и ссылку для скачивания.

    filename — латинское имя файла, например otchet.docx (кириллица заменяется);
    title — заголовок документа; paragraphs — список абзацев основного текста;
    table_headers — заголовки колонок таблицы; table_rows — строки таблицы
    (список списков ячеек-строк). Таблицу можно не передавать.
    """
    paragraphs = paragraphs or []
    table_headers = table_headers or []
    table_rows = table_rows or []
    if len(paragraphs) > MAX_PARAGRAPHS:
        raise ValueError(f"Абзацев больше {MAX_PARAGRAPHS} — сократите текст")
    for para in paragraphs:
        _check_text(para, MAX_PARAGRAPH_CHARS, "Абзац")
    _check_table(table_headers, table_rows)

    from docx import Document

    doc = Document()
    doc.add_heading(title[:500], level=0)  # python-docx экранирует XML сам
    for para in paragraphs:
        doc.add_paragraph(para)
    if table_headers or table_rows:
        columns = max([len(table_headers)] + [len(row) for row in table_rows])
        table = doc.add_table(rows=1, cols=columns)
        table.style = "Table Grid"
        for index, header in enumerate(table_headers):
            cell = table.rows[0].cells[index]
            cell.text = str(header)
            for run in cell.paragraphs[0].runs:
                run.bold = True
        for row in table_rows:
            cells = table.add_row().cells
            for index, value in enumerate(row):
                cells[index].text = str(value)
    name = _resolve_name(filename, ".docx")
    path = GEN_DIR / name
    doc.save(path)
    return _result(path, "создан")
