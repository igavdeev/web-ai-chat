"""docgen — изолированная песочница генерации документов (этап 18 PLAN.md).

FastAPI + MCP-сервер (Streamable HTTP, эндпоинт /mcp). Инструменты генерации
документов (create_docx, create_xlsx, create_pptx, create_pdf, export_txt)
добавляются на этапе 19; этап 18 даёт каркас песочницы и инструмент
проверки живости gen_ping.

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
import hashlib
import hmac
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


def _resolve_name(requested: str, ext: str) -> str:
    """Имя файла в /gen: модель может передать кириллицу или мусор — тогда
    используется заменное имя; расширение приводится к ext; при пересечении
    с существующим файлом добавляется суффикс -2, -3, ... (старые ссылки не
    должны начать отдавать новый файл)."""
    name = (requested or "").strip()
    if not SAFE_NAME_RE.fullmatch(name):
        name = ""
    stem, dot, dot_ext = name.rpartition(".")
    if not dot or ("." + dot_ext).lower() != ext:
        stem = stem or "document"
    candidate = f"{stem}{ext}"
    counter = 2
    while (GEN_DIR / candidate).exists():
        candidate = f"{stem}-{counter}{ext}"
        counter += 1
        if counter > 1000:
            raise ValueError("Слишком много файлов с таким именем — укажите другое имя")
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
        "Песочница генерации документов (этап 19): инструменты создают файлы .docx, .xlsx, .pptx, "
        ".pdf, .txt из переданных данных и возвращают подписанную ссылку скачивания. Передавайте "
        "ссылку пользователю дословно, не изменяя её; имена файлов — латиницей."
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
    doc.add_heading(html_escape(title)[:500], level=0)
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
        title=html_escape(title)[:200],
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