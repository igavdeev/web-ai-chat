"""Инструмент edit_pdf — частичная правка PDF (pypdf): метаданные, поворот,
выделение страниц, текстовый поверхный слой."""

import io

from docgen.config import GEN_DIR, MAX_PARAGRAPH_CHARS
from docgen.mcp import mcp
from docgen.models import PdfMetadata
from docgen.storage import _check_text, _edit_output_name, _load_source, _result


def _parse_page_spec(spec: str, total: int) -> list[int]:
    """Спецификация страниц PDF: 'all' либо перечисление '1,3,5-7' (1-based)
    → список индексов страниц по возрастанию без повторов."""
    text = (spec or "").strip().lower()
    if not text:
        raise ValueError("Не указана спецификация страниц")
    if text == "all":
        return list(range(1, total + 1))
    pages: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        bounds = [x.strip() for x in part.split("-")]
        try:
            if len(bounds) == 1:
                start = end = int(bounds[0])
            elif len(bounds) == 2:
                start, end = int(bounds[0]), int(bounds[1])
            else:
                raise ValueError
        except ValueError:
            raise ValueError(f"Некорректная спецификация страниц: {spec}") from None
        if start < 1 or end < start or end > total:
            raise ValueError(f"Страницы {part} вне диапазона 1–{total}")
        pages.update(range(start, end + 1))
    if not pages:
        raise ValueError(f"Некорректная спецификация страниц: {spec}")
    return sorted(pages)


def _pdf_metadata_dict(metadata: PdfMetadata) -> dict:
    """Поля метаданных PDF → словарь pypdf (ключи с косой чертой: /Title и т.п.)."""
    fields = {
        "/Title": metadata.title,
        "/Author": metadata.author,
        "/Subject": metadata.subject,
        "/Keywords": metadata.keywords,
    }
    result = {key: value.strip() for key, value in fields.items() if value.strip()}
    for value in result.values():
        _check_text(value, MAX_PARAGRAPH_CHARS, "Метаданные PDF")
    return result


@mcp.tool()
def edit_pdf(
    source_file: str | None = None,
    content_base64: str | None = None,
    filename: str | None = None,
    metadata: PdfMetadata | None = None,
    rotate_pages: str | None = None,
    rotate_degrees: int | None = None,
    extract_pages: str | None = None,
    overlay_text: str | None = None,
    overlay_pages: str | None = None,
    overlay_font_size: int = 14,
) -> str:
    """Частичная правка существующего PDF (pypdf): метаданные, поворот,
    выделение страниц, текстовый поверхный слой. Вернуть сводку, имя файла,
    размер и ссылку для скачивания.

    Источник и filename — как в edit_docx. Операции (нужна хотя бы одна):
    metadata — поля title/author/subject/keywords;
    rotate_pages + rotate_degrees (90/180/270) — поворот указанных страниц;
    extract_pages — оставить только указанные страницы (разделение);
    overlay_text (+ overlay_pages, по умолчанию «all», overlay_font_size
    6–72) — наложить текст на страницы ( кириллица, шрифт DejaVu).
    Спецификация страниц: «all» или «1,3,5-7». Слияние нескольких файлов:
    сначала extract_pages, затем create_pdf/merge на стороне вызывающего.
    Содержательная правка текста PDF не поддерживается — перегенерируйте
    документ через create_pdf из исходных данных.
    """
    if rotate_pages and rotate_degrees is None:
        raise ValueError("Для поворота укажите rotate_degrees (90/180/270)")
    if rotate_degrees is not None and (rotate_degrees not in (90, 180, 270) or not rotate_pages):
        raise ValueError("rotate_degrees — 90/180/270 и обязательно rotate_pages")
    if not any([metadata, rotate_pages, extract_pages, (overlay_text or "").strip()]):
        raise ValueError("Не заданы операции: metadata, rotate_pages, extract_pages, overlay_text")
    data = _load_source(source_file, content_base64, ".pdf")

    from pypdf import PdfReader, PdfWriter
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValueError("PDF запаролен — правка невозможна")
        total = len(reader.pages)
    except PdfReadError:
        raise ValueError("Не удалось прочитать PDF (повреждённый файл?)") from None
    writer = PdfWriter()
    parts: list[str] = []

    if extract_pages:
        selected = _parse_page_spec(extract_pages, total)
        for index in selected:
            writer.add_page(reader.pages[index - 1])
        parts.append(f"страниц выделено: {len(selected)} из {total}")
    else:
        selected = list(range(1, total + 1))
        for page in reader.pages:
            writer.add_page(page)
    if rotate_pages:
        # rotate_degrees гарантированно не None и в (90, 180, 270) —
        # валидация в начале edit_pdf (rotate_pages требует rotate_degrees)
        degrees = rotate_degrees
        for index in _parse_page_spec(rotate_pages, len(writer.pages)):
            writer.pages[index - 1].rotate(degrees)
        parts.append(f"поворот {degrees}° на {rotate_pages}")
    if metadata:
        meta = _pdf_metadata_dict(metadata)
        if meta:
            writer.add_metadata(meta)
            parts.append("метаданные записаны")
        else:
            parts.append("метаданные пусты — не записаны")
    if (overlay_text or "").strip():
        parts.append(_apply_pdf_overlay(writer, overlay_text, overlay_pages or "all", overlay_font_size))

    name = _edit_output_name(filename, source_file, ".pdf")
    path = GEN_DIR / name
    with open(path, "wb") as output:
        writer.write(output)
    return _result(path, "сохранён", "; ".join(parts) + ".")


def _apply_pdf_overlay(writer, text: str, pages_spec: str, font_size: int) -> str:
    """Текстовый поверхный слой (этап 34): PDF-страница с текстом накладывается
    на указанные страницы исходного документа."""
    from pypdf import PdfReader
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    if not 6 <= font_size <= 72:
        raise ValueError("overlay_font_size — в диапазоне 6–72")
    _check_text(text, MAX_PARAGRAPH_CHARS, "Текст наложения")
    if "DejaVu" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("DejaVu", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
    buffer = io.BytesIO()
    page_width, page_height = writer.pages[0].mediabox.width, writer.pages[0].mediabox.height
    drawable = canvas.Canvas(buffer, pagesize=(page_width, page_height))
    drawable.setFont("DejaVu", font_size)
    text_object = drawable.beginText(2 * cm, page_height - 2 * cm)
    for line in text.splitlines() or [text]:
        text_object.textLine(line)
    drawable.drawText(text_object)
    drawable.showPage()
    drawable.save()
    buffer.seek(0)
    overlay = PdfReader(buffer)
    selected = _parse_page_spec(pages_spec, len(writer.pages))
    for index in selected:
        writer.pages[index - 1].merge_page(overlay.pages[0])
    return f"текст наложен на {len(selected)} стр. (spec {pages_spec})"
