"""Инструмент edit_pptx — правка презентации PowerPoint (.pptx)."""

import io

from docgen.config import GEN_DIR
from docgen.editors.common import _check_replacements, _replace_in_text_frame
from docgen.mcp import mcp
from docgen.models import Replacement
from docgen.storage import _edit_output_name, _load_source, _result


@mcp.tool()
def edit_pptx(
    source_file: str | None = None,
    content_base64: str | None = None,
    filename: str | None = None,
    replacements: list[Replacement] | None = None,
) -> str:
    """Правка существующей презентации PowerPoint (.pptx): замена текста на
    слайдах и в таблицах. Вернуть сводку, имя файла, размер и ссылку для
    скачивания.

    Источник и filename — как в edit_docx; replacements — список пар
    «найти/заменить» (учёт регистровый, все вхождения). Ограничение библиотеки:
    заметки к слайдам не правятся. Нужна хотя бы одна замена.
    """
    replacements = _check_replacements(replacements)
    if not replacements:
        raise ValueError("Не заданы операции: replacements")
    data = _load_source(source_file, content_base64, ".pptx")

    from pptx import Presentation

    deck = Presentation(io.BytesIO(data))
    parts: list[str] = []
    for item in replacements:
        count = 0
        for slide in deck.slides:
            for shape in slide.shapes:
                if shape.has_text_frame:
                    count += _replace_in_text_frame(shape.text_frame, item.old, item.new)
                if getattr(shape, "has_table", False) and shape.has_table:
                    for row in shape.table.rows:
                        for cell in row.cells:
                            count += _replace_in_text_frame(cell.text_frame, item.old, item.new)
        parts.append(f"«{item.old}» → «{item.new}»: {count}")
        if count == 0:
            parts[-1] += " (вхождений не найдено)"
    name = _edit_output_name(filename, source_file, ".pptx")
    path = GEN_DIR / name
    deck.save(path)
    return _result(path, "сохранён", "; ".join(parts) + ".")
