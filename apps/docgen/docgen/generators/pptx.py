"""Инструмент create_pptx — создание презентации PowerPoint (.pptx)."""

from docgen.config import GEN_DIR, MAX_BULLETS, MAX_PARAGRAPH_CHARS, MAX_SLIDES
from docgen.mcp import mcp
from docgen.models import PptxSlide
from docgen.storage import _check_text, _resolve_name, _result


@mcp.tool()
def create_pptx(filename: str, slides: list[PptxSlide]) -> str:
    """Создать презентацию PowerPoint (.pptx): слайды с заголовками, пунктами
    тела и заметками докладчика. Вернуть имя файла, размер и ссылку для
    скачивания.

    filename — латинское имя файла, например prezentaciya.pptx; slides —
    список слайдов: title — заголовок, bullets — пункты тела слайда,
    notes — заметки к слайду (можно не передавать).
    """
    if not slides:
        raise ValueError("Нужен хотя бы один слайд")
    if len(slides) > MAX_SLIDES:
        raise ValueError(f"Слайдов больше {MAX_SLIDES} — сократите презентацию")
    for slide in slides:
        if len(slide.bullets) > MAX_BULLETS:
            raise ValueError(f"Пунктов на слайд больше {MAX_BULLETS} — сократите слайд")
        for bullet in slide.bullets:
            _check_text(bullet, MAX_PARAGRAPH_CHARS, "Пункт слайда")
        _check_text(slide.notes or "", MAX_PARAGRAPH_CHARS, "Заметки слайда")

    from pptx import Presentation

    deck = Presentation()
    for slide in slides:
        pptx_slide = deck.slides.add_slide(deck.slide_layouts[1])  # Title and Content
        pptx_slide.shapes.title.text = slide.title[:500]
        body = pptx_slide.placeholders[1].text_frame
        bullets = [bullet for bullet in slide.bullets if bullet.strip()][:MAX_BULLETS]
        if bullets:
            body.text = bullets[0]
            for bullet in bullets[1:]:
                body.add_paragraph().text = bullet
        if (slide.notes or "").strip():
            pptx_slide.notes_slide.notes_text_frame.text = slide.notes
    name = _resolve_name(filename, ".pptx")
    path = GEN_DIR / name
    deck.save(path)
    return _result(path, "создан")
