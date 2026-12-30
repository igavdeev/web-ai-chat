"""docgen — изолированная песочница генерации документов (этап 18 PLAN.md).

FastAPI + MCP-сервер (Streamable HTTP, эндпоинт /mcp). Инструменты генерации
документов (create_docx, create_xlsx, create_pptx, create_pdf, export_txt)
добавляются на этапе 19; этап 18 даёт каркас песочницы и инструмент
проверки живости gen_ping. Этап 34: инструменты правки существующих файлов
(edit_docx, edit_xlsx, edit_pptx, edit_pdf, edit_txt) — вход: имя файла
в /gen либо base64 (до 10 МБ), выход: изменённый файл и подписанная ссылка.

Сгенерированные файлы пишутся в /gen (bind mount ./data/gen на хосте) и
отдаются пользователю через GET /gen/<файл>?exp=<unix>&token=<HMAC-SHA256>.
Токен = HMAC-SHA256(DOCGEN_SIGNING_KEY, "<файл>|<exp>"), base64url без
выравнивания. Старые файлы автоматически удаляются (задача очистки, по
умолчанию раз в час, срок хранения DOCGEN_MAX_AGE_SECONDS, по умолчанию
24 часа).

Доступа в интернет нет: все зависимости в запечены в образ при сборке,
код не выполняет исходящих запросов.
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import io
import logging
from html import escape as html_escape
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

GEN_DIR = Path(os.environ.get("DOCGEN_GEN_DIR", "/gen"))
SIGNING_KEY = os.environ.get("DOCGEN_SIGNING_KEY", "")
PUBLIC_BASE_URL = os.environ.get("DOCGEN_PUBLIC_BASE_URL", "https://192.168.10.10")
LINK_TTL_SECONDS = int(os.environ.get("DOCGEN_LINK_TTL_SECONDS", "86400"))
MAX_AGE_SECONDS = float(os.environ.get("DOCGEN_MAX_AGE_SECONDS", "86400"))
CLEANUP_INTERVAL_SECONDS = int(os.environ.get("DOCGEN_CLEANUP_INTERVAL_SECONDS", "3600"))

# Имя файла: латиница/цифры/точка/дефис/подчёркивание, без элементов пути
# (защита от path traversal и подозрительных имён).
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

log = logging.getLogger("docgen")

if not SIGNING_KEY:
    raise RuntimeError("DOCGEN_SIGNING_KEY не задан — отказ запуска (см. .env.example)")


def make_token(filename: str, exp: int) -> str:
    """Токен ссылки скачивания: HMAC-SHA256("<файл>|<exp>"), base64url без выравнивания."""
    digest = hmac.new(SIGNING_KEY.encode(), f"{filename}|{exp}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def make_link(filename: str, ttl_seconds: int | None = None) -> str:
    """Полная ссылка скачивания с временем жизни (TTL); используется инструментами этапа 19."""
    exp = int(time.time()) + (LINK_TTL_SECONDS if ttl_seconds is None else ttl_seconds)
    return f"{PUBLIC_BASE_URL.rstrip('/')}/gen/{filename}?exp={exp}&token={make_token(filename, exp)}"


async def _cleanup_loop() -> None:
    """Периодически удаляет из /gen файлы старше MAX_AGE_SECONDS."""
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        try:
            cutoff = time.time() - MAX_AGE_SECONDS
            removed = 0
            for path in GEN_DIR.iterdir():
                try:
                    if path.is_file() and path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
                except OSError:
                    continue
            if removed:
                log.info("Автоочистка: удалено %d старых файлов из %s", removed, GEN_DIR)
        except asyncio.CancelledError:
            raise
        except Exception:  # очистка не должна ронять сервис
            log.exception("Ошибка автоочистки")


# --- Генерация документов: ограничения объёма и общие помощники (этап 19) ---
# Жёсткие пределы защитывают песочницу от огромных файлов и подборок в
# аргументах инструментов; содержательные ошибки возвращаются модели текстом
# (MCP isError), чтобы она могла сократить данные и повторить вызов.

MAX_PARAGRAPHS = 2000  # абзацев в docx/pdf
MAX_PARAGRAPH_CHARS = 20000  # знаков в одном абзаце
MAX_TABLE_ROWS = 500  # строк в таблице docx/pdf
MAX_TABLE_COLS = 30  # колонок в таблице docx/pdf
MAX_CELL_CHARS = 2000  # знаков в одной ячейке
MAX_SHEETS = 10  # листов в xlsx
MAX_ROWS_PER_SHEET = 10000  # строк данных на лист xlsx
MAX_SLIDES = 50  # слайдов в pptx
MAX_BULLETS = 30  # пунктов тела на слайд pptx
MAX_TXT_CHARS = 2000000  # знаков в export_txt (~2 МБ UTF-8)
MAX_INPUT_BYTES = 10 * 1024 * 1024  # входной файл правки (этап 34): как загрузка OWUI
MAX_REPLACEMENTS = 100  # пар «найти/заменить» на один вызов правки
MAX_CELL_EDITS = 1000  # ячеек на один вызов правки xlsx


# --- Модели параметров инструментов (объявлены до помощников: аннотации
# функций выполняются в момент определения) ---


class Replacement(BaseModel):
    """Пара «найти/заменить» для правки текста (учёт регистровый, все вхождения)."""

    old: str = Field(description="Искомый текст (дословно, с учётом регистра)")
    new: str = Field(description="Замена")


class CellEdit(BaseModel):
    """Правка одной ячейки книги xlsx."""

    sheet: str = Field(default="", description="Имя листа; пусто — активный лист")
    cell: str = Field(description="Адрес ячейки, например A1")
    value: str = Field(description="Новое значение (числовые строки сохраняются числами; пустая строка — очистить ячейку)")


class SheetRename(BaseModel):
    """Переименование листа книги xlsx."""

    old: str = Field(description="Текущее имя листа")
    new: str = Field(description="Новое имя (до 31 знака)")


class PdfMetadata(BaseModel):
    """Метаданные PDF-документа."""

    title: str = Field(default="", description="Заголовок документа")
    author: str = Field(default="", description="Автор")
    subject: str = Field(default="", description="Тема")
    keywords: str = Field(default="", description="Ключевые слова")


def _resolve_name(requested: str, ext: str) -> str:
    """Имя файла в /gen: модель может передать кириллицу или мусор — тогда
    используется заменное имя; расширение приводится к ext; при пересечении
    с существующим файлом добавляется суффикс -2, -3, ... (старые ссылки не
    должны начать отдавать новый файл).

    Выбор имени атомарен: файл резервируется через O_CREAT|O_EXCL, поэтому два
    одновременных вызова с одинаковым именем получают разные имена и не
    перезаписывают друг друга. Зарезервированный файл затем перезаписывается
    инструментом; если генерация упала — в /gen остаётся пустая заглушка, её
    удалит периодическая автоочистка."""
    name = (requested or "").strip()
    if not SAFE_NAME_RE.fullmatch(name):
        name = ""
    stem, dot, dot_ext = name.rpartition(".")
    if not dot or ("." + dot_ext).lower() != ext:
        stem = stem or "document"
    candidate = f"{stem}{ext}"
    counter = 2
    while True:
        path = GEN_DIR / candidate
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            candidate = f"{stem}-{counter}{ext}"
            counter += 1
            if counter > 1000:
                raise ValueError("Слишком много файлов с таким именем — укажите другое имя")
            continue
        os.close(fd)
        return candidate


def _check_text(value: str, limit: int, what: str) -> str:
    if len(value) > limit:
        raise ValueError(f"{what}: строка длиннее {limit} знаков — сократите входные данные")
    return value


def _check_table(headers: list[str], rows: list[list[str]]) -> None:
    if len(headers) > MAX_TABLE_COLS:
        raise ValueError(f"Заголовков больше {MAX_TABLE_COLS} — сократите таблицу")
    if len(rows) > MAX_TABLE_ROWS:
        raise ValueError(f"Строк больше {MAX_TABLE_ROWS} — сократите таблицу")
    for row in rows:
        if len(row) > MAX_TABLE_COLS:
            raise ValueError(f"Строка длиннее {MAX_TABLE_COLS} колонок — сократите таблицу")
        for cell in row:
            if len(str(cell)) > MAX_CELL_CHARS:
                raise ValueError(f"Ячейка длиннее {MAX_CELL_CHARS} знаков — сократите данные")
    for header in headers:
        if len(str(header)) > MAX_CELL_CHARS:
            raise ValueError(f"Заголовок длиннее {MAX_CELL_CHARS} знаков — сократите данные")


def _write_and_link(path: Path) -> str:
    """Итоговый ответ инструмента: имя файла, размер и подписанная ссылка."""
    size = path.stat().st_size
    hours = max(1, LINK_TTL_SECONDS // 3600)
    return (
        f"Файл {path.name} создан ({size} байт). "
        f"Ссылка для скачивания (действует {hours} ч.): {make_link(path.name)}"
    )


def _load_source(source_file: str | None, content_base64: str | None, ext: str) -> bytes:
    """Входные данные правки (этап 34): ровно один источник — имя файла в /gen
    (расширение должно совпадать с ext) либо base64-строка (до MAX_INPUT_BYTES)."""
    if bool(source_file) == bool(content_base64):
        raise ValueError("Нужен ровно один источник: source_file (имя файла в /gen) или content_base64")
    if source_file:
        name = source_file.strip()
        if not SAFE_NAME_RE.fullmatch(name):
            raise ValueError("Недопустимое имя файла-источника")
        _, dot, dot_ext = name.rpartition(".")
        if ("." + dot_ext).lower() != ext:
            raise ValueError(f"Файл-источник должен иметь расширение {ext}")
        path = GEN_DIR / name
        if not path.is_file():
            raise ValueError(f"Файл-источник не найден в /gen: {name}")
        return path.read_bytes()
    if len(content_base64) > MAX_INPUT_BYTES * 2:
        raise ValueError(f"Файл больше {MAX_INPUT_BYTES // (1024 * 1024)} МБ — сократите входные данные")
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Некорректная base64-строка файла") from None
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"Файл больше {MAX_INPUT_BYTES // (1024 * 1024)} МБ — сократите входные данные")
    return data


def _edit_output_name(filename: str | None, source_file: str | None, ext: str) -> str:
    """Имя результата правки: переданное filename либо производное от источника
    (суффикс -edited); коллизии в /gen разбирает _resolve_name."""
    if (filename or "").strip():
        return _resolve_name(filename, ext)
    stem = source_file.rpartition(".")[0] if source_file else ""
    stem = f"{stem}-edited" if stem else "document-edited"
    return _resolve_name(f"{stem}{ext}", ext)


def _edit_result(path: Path, summary: str) -> str:
    """Итоговый ответ инструмента правки: сводка операций, размер, ссылка."""
    size = path.stat().st_size
    hours = max(1, LINK_TTL_SECONDS // 3600)
    return f"{summary} Файл {path.name} сохранён ({size} байт). " \
        f"Ссылка для скачивания (действует {hours} ч.): {make_link(path.name)}"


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


def _cell_value(value: str):
    """Числовые строки — числами (иначе в Excel они текст); ведущие нули и
    числа длиннее 15 цифр (потеря точности Excel) остаются строками."""
    s = value.strip()
    if re.fullmatch(r"-?\d+", s):
        digits = s.lstrip("-")
        if (digits.startswith("0") and len(digits) > 1) or len(digits) > 15:
            return value
        return int(s)
    if re.fullmatch(r"-?\d+[.,]\d+", s):
        normalized = s.replace(",", ".")
        if len(normalized.replace(".", "").lstrip("-")) <= 15:
            return float(normalized)
    return value


class XlsxSheet(BaseModel):
    """Один лист книги xlsx."""

    name: str = Field(description="Имя листа (до 31 знака)")
    headers: list[str] = Field(default_factory=list, description="Заголовки колонок — первая строка листа")
    rows: list[list[str]] = Field(
        default_factory=list, description="Строки данных; каждая строка — список ячеек (значениями-строками)"
    )


class PptxSlide(BaseModel):
    """Один слайд презентации pptx."""

    title: str = Field(description="Заголовок слайда")
    bullets: list[str] = Field(default_factory=list, description="Пункты тела слайда (маркированный список)")
    notes: str = Field(default="", description="Заметки к слайду (для докладчика)")


# --- MCP-сервер: gen_ping (этап 18) и инструменты документов (этап 19) ---
mcp = MCPServer(
    name="docgen",
    version="1.0.0",
    instructions=(
        "Песочница генерации и правки документов (этапы 19, 34): инструменты создают файлы .docx, "
        ".xlsx, .pptx, .pdf, .txt из переданных данных и правят существующие файлы (источник — имя "
        "файла в /gen либо base64 до 10 МБ); все возвращают подписанную ссылку скачивания. "
        "Передавайте ссылку пользователю дословно, не изменяя её; имена файлов — латиницей."
    ),
)


@mcp.tool()
def gen_ping() -> str:
    """Проверка живости сервиса docgen: возвращает 'pong' и текущее время сервера."""
    return f"pong {int(time.time())}"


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
    return _write_and_link(path)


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
        for row in [sheet.headers] + sheet.rows:
            for column, value in enumerate(row, start=1):
                widths[column] = max(widths.get(column, 8), min(len(str(value)) + 2, 60))
        for column, width in widths.items():
            worksheet.column_dimensions[get_column_letter(column)].width = width
    name = _resolve_name(filename, ".xlsx")
    path = GEN_DIR / name
    book.save(path)
    return _write_and_link(path)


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
    return _write_and_link(path)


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
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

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
        columns = max([len(table_headers)] + [len(row) for row in table_rows])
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
    return _write_and_link(path)


@mcp.tool()
def export_txt(filename: str, content: str) -> str:
    """Сохранить обычный текст как файл .txt (кодировка UTF-8) и вернуть имя
    файла, размер и ссылку для скачивания.

    filename — латинское имя файла, например soobshhenie.txt; content — полный
    текст файла.
    """
    _check_text(content, MAX_TXT_CHARS, "Текст")
    name = _resolve_name(filename, ".txt")
    path = GEN_DIR / name
    path.write_text(content, encoding="utf-8")
    return _write_and_link(path)


# --- Правка существующих файлов (этап 34) ---
# Вход: имя файла в /gen (например, ранее созданный create_* инструментом) либо
# base64-строка файла (до 10 МБ). Выход: изменённый файл под новым именем
# (по умолчанию — исходное имя с суффиксом -edited) и подписанная ссылка.
# Изоляция песочницы не меняется: запись только в /gen, tmpfs для временных
# файлов, те же лимиты объёма и подпись ссылок.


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
    return _edit_result(path, "; ".join(parts) + ".")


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
    return _edit_result(path, "; ".join(parts) + ".")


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
    return _edit_result(path, "; ".join(parts) + ".")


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
    return _edit_result(path, "; ".join(parts) + ".")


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
    return _edit_result(path, "; ".join(parts) + ".")


# Защита от DNS rebinding (OWUI подключается с Host: docgen:8090; с хоста —
# 127.0.0.1:8090 / localhost:8090). Сервис не доступен браузерам: только
# loopback и внутренняя сеть ai; Caddy маршрутизирует лишь /gen/*, не /mcp.
_transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["docgen:8090", "127.0.0.1:8090", "localhost:8090", "[::1]:8090"],
    allowed_origins=["http://127.0.0.1:8090", "http://localhost:8090"],
)

# Эндпоинт MCP доступен точно по пути /mcp — без перенаправлений на /mcp/
# (redirect_slashes в Starlette отдал бы 307, а MCP-клиенты его не следуют).
# Подприложение монтируется в корень "/" и только в самом конце файла, после
# всех остальных маршрутов, — так приоритет остаются у маршрутов FastAPI.
mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    transport_security=_transport_security,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Примонтированные Starlette-подприложения сами lifespan-событий не
    # получают: task group менеджера сессий (streamable HTTP) запускается из
    # lifespan родительского приложения.
    async with mcp_app.router.lifespan_context(mcp_app):
        task = asyncio.create_task(_cleanup_loop())
        yield
        task.cancel()


app = FastAPI(title="docgen", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    """Healthcheck для docker-compose и внешнего наблюдения."""
    return {"status": "ok"}


@app.get("/gen/{filename}")
def download_gen_file(filename: str, exp: str = "", token: str = ""):
    """Отдача сгенерированного файла: только с валидным токеном и не истёкшим exp.

    Любой сбой (нет/неверен/истёк токен, нет файла) — 403, чтобы не раскрывать
    сам факт существования файла.
    """
    if not SAFE_NAME_RE.fullmatch(filename):
        raise HTTPException(status_code=403, detail="Недопустимое имя файла")
    try:
        exp_int = int(exp)
    except ValueError:
        raise HTTPException(status_code=403, detail="Некорректная ссылка") from None
    if not token or not hmac.compare_digest(make_token(filename, exp_int), token):
        raise HTTPException(status_code=403, detail="Неверный токен")
    if exp_int < time.time():
        raise HTTPException(status_code=403, detail="Срок ссылки истёк")
    path = (GEN_DIR / filename).resolve()
    if not path.is_relative_to(GEN_DIR.resolve()) or not path.is_file():
        raise HTTPException(status_code=403, detail="Файл не найден")
    return FileResponse(
        path,
        filename=filename,
        media_type="application/octet-stream",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# Монтирование в самом конце: корневой Mount перехватывает всё, что не совпало
# с маршрутами выше (эндпоинт MCP по пути /mcp).
app.mount("/", mcp_app)