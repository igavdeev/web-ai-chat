"""Общие помощники правки текста: замены в абзацах и текстовых фреймах,
проверка списка пар «найти/заменить»."""

from docgen.config import MAX_PARAGRAPH_CHARS, MAX_REPLACEMENTS
from docgen.models import Replacement
from docgen.storage import _check_text


def _replace_in_paragraph(paragraph, old: str, new: str) -> int:
    """Замена во всех вхождениях old в абзаце; возвращает число замен."""
    count = 0
    for run in paragraph.runs:
        if old in run.text:
            count += run.text.count(old)
            run.text = run.text.replace(old, new)
    if count == 0 and old in paragraph.text:
        # вхождение разбито между run-ами: текст сливается в первый run
        # (форматирование правленого абзаца не сохраняется)
        count = paragraph.text.count(old)
        joined = paragraph.text.replace(old, new)
        if paragraph.runs:
            paragraph.runs[0].text = joined
            for run in paragraph.runs[1:]:
                run.text = ""
    return count


def _replace_in_text_frame(text_frame, old: str, new: str) -> int:
    """Замена во всех абзацах текстового фрейма (слайд, ячейка таблицы)."""
    return sum(_replace_in_paragraph(paragraph, old, new) for paragraph in text_frame.paragraphs)


def _check_replacements(replacements: list[Replacement] | None) -> list[Replacement]:
    replacements = replacements or []
    if len(replacements) > MAX_REPLACEMENTS:
        raise ValueError(f"Замен больше {MAX_REPLACEMENTS} — сократите список")
    for item in replacements:
        _check_text(item.old, MAX_PARAGRAPH_CHARS, "Искомый текст")
        _check_text(item.new, MAX_PARAGRAPH_CHARS, "Замена")
        if not item.old:
            raise ValueError("Искомый текст пуст — нечего заменять")
    return replacements
