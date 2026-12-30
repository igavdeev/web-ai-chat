"""Инструмент create_xlsx — создание книги Excel (.xlsx)."""

from docgen.config import GEN_DIR, MAX_ROWS_PER_SHEET, MAX_SHEETS
from docgen.mcp import mcp
from docgen.models import XlsxSheet
from docgen.storage import _cell_value, _check_table, _resolve_name, _result


@mcp.tool()
def create_xlsx(filename: str, sheets: list[XlsxSheet]) -> str:
    """Создать книгу Excel (.xlsx): один или несколько листов с заголовками и
    данными. Вернуть имя файла, размер и ссылку для скачивания.

    filename — латинское имя файла, например otchet.xlsx; sheets — список
    листов: у каждого имя (name), заголовки колонок (headers) и строки данных
    (rows — список списков ячеек-строк). Числа в ячейках передаются строками.
    """
    if not sheets:
        raise ValueError("Нужен хотя бы один лист")
    if len(sheets) > MAX_SHEETS:
        raise ValueError(f"Листов больше {MAX_SHEETS} — сократите книгу")
    for sheet in sheets:
        if len(sheet.rows) > MAX_ROWS_PER_SHEET:
            raise ValueError(f"Строк на лист больше {MAX_ROWS_PER_SHEET} — сократите данные")
        _check_table(sheet.headers, sheet.rows)

    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    bold = Font(bold=True)
    book = Workbook()
    book.remove(book.active)
    for sheet in sheets:
        worksheet = book.create_sheet(title=(sheet.name.strip() or "Лист")[:31])
        for column, header in enumerate(sheet.headers, start=1):
            cell = worksheet.cell(row=1, column=column, value=str(header))
            cell.font = bold
        for row_index, row in enumerate(sheet.rows, start=2):
            for column, value in enumerate(row, start=1):
                worksheet.cell(row=row_index, column=column, value=_cell_value(str(value)))
        widths: dict[int, int] = {}
        for row in [sheet.headers, *sheet.rows]:
            for column, value in enumerate(row, start=1):
                widths[column] = max(widths.get(column, 8), min(len(str(value)) + 2, 60))
        for column, width in widths.items():
            worksheet.column_dimensions[get_column_letter(column)].width = width
    name = _resolve_name(filename, ".xlsx")
    path = GEN_DIR / name
    book.save(path)
    return _result(path, "создан")
