"""Инструмент edit_xlsx — правка книги Excel (.xlsx)."""

import io
import re

from docgen.config import GEN_DIR, MAX_CELL_EDITS
from docgen.mcp import mcp
from docgen.models import CellEdit, SheetRename
from docgen.storage import _cell_value, _edit_output_name, _load_source, _result


@mcp.tool()
def edit_xlsx(
    source_file: str | None = None,
    content_base64: str | None = None,
    filename: str | None = None,
    set_cells: list[CellEdit] | None = None,
    rename_sheets: list[SheetRename] | None = None,
) -> str:
    """Правка существующей книги Excel (.xlsx): значения ячеек и переименование
    листов; форматирование и формулы нетронутых ячеек сохраняются. Вернуть
    сводку, имя файла, размер и ссылку для скачивания.

    Источник и filename — как в edit_docx. set_cells — правки ячеек: sheet
    (имя листа; пусто — активный), cell (адрес, например A1), value (новое
    значение; числовые строки сохраняются числами, пустая строка — очистить
    ячейку). rename_sheets — переименования (old, new); применять после
    правок ячеек, если лист переименовывается. Нужна хотя бы одна операция.
    """
    set_cells = set_cells or []
    rename_sheets = rename_sheets or []
    if not set_cells and not rename_sheets:
        raise ValueError("Не заданы операции: set_cells, rename_sheets")
    if len(set_cells) > MAX_CELL_EDITS:
        raise ValueError(f"Ячеек больше {MAX_CELL_EDITS} — сократите список")
    data = _load_source(source_file, content_base64, ".xlsx")

    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(data))
    parts: list[str] = []
    if set_cells:
        for item in set_cells:
            sheet_name = item.sheet.strip()
            if sheet_name:
                if sheet_name not in book.sheetnames:
                    raise ValueError(f"Лист не найден: {sheet_name}")
                worksheet = book[sheet_name]
            else:
                worksheet = book.active
            address = item.cell.strip().upper()
            if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", address):
                raise ValueError(f"Некорректный адрес ячейки: {item.cell}")
            worksheet[address] = _cell_value(item.value)
        parts.append(f"ячеек исправлено: {len(set_cells)}")
    if rename_sheets:
        for item in rename_sheets:
            old = item.old.strip()
            new = item.new.strip()[:31]
            if old not in book.sheetnames:
                raise ValueError(f"Лист не найден: {old}")
            if new in book.sheetnames:
                raise ValueError(f"Лист с таким именем уже есть: {new}")
            book[old].title = new
            parts.append(f"лист {old} → {new}")
    name = _edit_output_name(filename, source_file, ".xlsx")
    path = GEN_DIR / name
    book.save(path)
    return _result(path, "сохранён", "; ".join(parts) + ".")
