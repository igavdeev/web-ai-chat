"""Инструмент create_pdf — создание PDF-документа (A4, кириллица)."""

from html import escape as html_escape

from docgen.config import GEN_DIR, MAX_PARAGRAPH_CHARS, MAX_PARAGRAPHS
from docgen.mcp import mcp
from docgen.storage import _check_table, _check_text, _resolve_name, _result


@mcp.tool()
def create_pdf(
    filename: str,
    title: str,
    paragraphs: list[str] | None = None,
    table_headers: list[str] | None = None,
    table_rows: list[list[str]] | None = None,
) -> str:
    """Создать PDF-документ (A4, кириллица): заголовок, абзацы текста и
    необязательную таблицу. Вернуть имя файла, размер и ссылку для скачивания.

    Параметры те же, что у create_docx: filename (латинское имя, например
    otchet.pdf), title, paragraphs, table_headers, table_rows.
    """
    paragraphs = paragraphs or []
    table_headers = table_headers or []
    table_rows = table_rows or []
    if len(paragraphs) > MAX_PARAGRAPHS:
        raise ValueError(f"Абзацев больше {MAX_PARAGRAPHS} — сократите текст")
    for para in paragraphs:
        _check_text(para, MAX_PARAGRAPH_CHARS, "Абзац")
    _check_table(table_headers, table_rows)

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    if "DejaVu" not in pdfmetrics.getRegisteredFontNames():
        # Шрифт DejaVu (юникод-кириллица) запечён в образ: fonts-dejavu-core.
        pdfmetrics.registerFont(TTFont("DejaVu", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
        pdfmetrics.registerFont(TTFont("DejaVu-Bold", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))
    title_style = ParagraphStyle("docgen-title", fontName="DejaVu-Bold", fontSize=16, leading=20, spaceAfter=14)
    body_style = ParagraphStyle("docgen-body", fontName="DejaVu", fontSize=11, leading=15, spaceAfter=8)
    cell_style = ParagraphStyle("docgen-cell", fontName="DejaVu", fontSize=9, leading=12)

    name = _resolve_name(filename, ".pdf")
    path = GEN_DIR / name
    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        title=title[:200],  # метаданные — не разметка, экранирование не нужно
    )
    story = [Paragraph(html_escape(title), title_style)]
    for para in paragraphs:
        story.append(Paragraph(html_escape(para).replace("\n", "<br/>"), body_style))
    if table_headers or table_rows:
        data = [[Paragraph(html_escape(str(cell)), cell_style) for cell in row] for row in table_rows]
        if table_headers:
            data.insert(0, [Paragraph(html_escape(str(header)), cell_style) for header in table_headers])
        table = Table(data, repeatRows=1 if table_headers else 0)
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8E8E8")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(Spacer(1, 6))
        story.append(table)
    doc.build(story)
    return _result(path, "создан")
