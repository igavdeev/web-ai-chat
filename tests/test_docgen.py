"""Смоук-тесты docgen (PLAN E1): MCP-инструменты, подписанные ссылки, /health.

Запускаются без контейнера: httpx ASGITransport. MCP-сценарии объединены в
один тест намеренно: lifespan родительского приложения поднимает anyio task
group менеджера MCP-сессий, а объект MCPServer живёт на уровне модуля —
повторный вход в lifespan с новым event loop (каждый тест pytest-asyncio
заводит свой) падает, а выход из cancel scope в чужой задаче запрещён anyio.
Один вход/выход в одном задании — единственная устойчивая схема.

Base URL — 127.0.0.1:8090: MCP SDK (TransportSecurityMiddleware) допускает
только allowed_hosts из конфига приложения.
"""

import json
import time

import httpx
from conftest import GEN_DIR, docgen

BASE_URL = "http://127.0.0.1:8090"
ACCEPT = "application/json, text/event-stream"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "pytest-e1", "version": "0"},
    },
}


def _parse(resp: httpx.Response):
    """Разобрать ответ MCP: application/json или SSE (строки data:)."""
    if "text/event-stream" in resp.headers.get("content-type", ""):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise AssertionError("в SSE-ответе нет строки data:")
    return resp.json()


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=docgen.app), base_url=BASE_URL)


async def _call(client: httpx.AsyncClient, sid: str, name: str, arguments: dict):
    """Один tools/call; возвращает result JSON-RPC."""
    resp = await client.post(
        "/mcp",
        headers={"Accept": ACCEPT, "Mcp-Session-Id": sid},
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert resp.status_code == 200, resp.text
    return _parse(resp)["result"]


def _text(result: dict) -> str:
    return "".join(c.get("text", "") for c in result.get("content", []))


async def test_health():
    async with _client() as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_mcp_tools_suite():
    """Полный MCP-сценарий: ping, 5 форматов, дубли имён, правки, ошибки."""
    async with docgen.app.router.lifespan_context(docgen.app), _client() as client:
        resp = await client.post("/mcp", headers={"Accept": ACCEPT}, json=INIT)
        assert resp.status_code == 200, resp.text
        sid = resp.headers["mcp-session-id"]
        await client.post(
            "/mcp",
            headers={"Accept": ACCEPT, "Mcp-Session-Id": sid},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        # --- gen_ping ---
        r = await _call(client, sid, "gen_ping", {})
        assert _text(r).startswith("pong"), _text(r)

        # --- все пять форматов ---
        r = await _call(
            client,
            sid,
            "create_docx",
            {
                "filename": "e1-docx.docx",
                "title": "Отчёт E1",
                "paragraphs": ["Первый абзац", "Второй абзац"],
            },
        )
        assert "/gen/" in _text(r)
        r = await _call(
            client,
            sid,
            "create_xlsx",
            {
                "filename": "e1-xlsx.xlsx",
                "sheets": [{"name": "Лист1", "headers": ["A", "B"], "rows": [["1", "2"]]}],
            },
        )
        assert "/gen/" in _text(r)
        r = await _call(
            client,
            sid,
            "create_pptx",
            {
                "filename": "e1-pptx.pptx",
                "slides": [{"title": "Слайд 1", "bullets": ["пункт"], "notes": "заметка"}],
            },
        )
        assert "/gen/" in _text(r)
        r = await _call(
            client,
            sid,
            "create_pdf",
            {
                "filename": "e1-pdf.pdf",
                "title": "PDF E1",
                "paragraphs": ["абзац"],
                "table_headers": ["к1", "к2"],
                "table_rows": [["а", "б"]],
            },
        )
        assert "/gen/" in _text(r)
        r = await _call(
            client,
            sid,
            "export_txt",
            {
                "filename": "e1-txt.txt",
                "content": "привет\nмир",
            },
        )
        assert "/gen/" in _text(r)

        import docx
        import openpyxl
        import pypdf
        from pptx import Presentation

        d = docx.Document(GEN_DIR / "e1-docx.docx")
        full = "\n".join(p.text for p in d.paragraphs)
        assert "Отчёт E1" in full and "Первый абзац" in full

        wb = openpyxl.load_workbook(GEN_DIR / "e1-xlsx.xlsx")
        ws = wb["Лист1"]
        # Числовые строки create_xlsx сохраняет числами (контракт CellEdit)
        assert ws["A1"].value == "A" and ws["B2"].value == 2

        prs = Presentation(GEN_DIR / "e1-pptx.pptx")
        assert len(prs.slides) == 1
        assert prs.slides[0].shapes.title.text == "Слайд 1"

        reader = pypdf.PdfReader(GEN_DIR / "e1-pdf.pdf")
        assert len(reader.pages) >= 1

        assert (GEN_DIR / "e1-txt.txt").read_text(encoding="utf-8") == "привет\nмир"

        # --- дубли имени → суффикс -2 (A7: атомарное бронирование) ---
        await _call(client, sid, "export_txt", {"filename": "dup.txt", "content": "one"})
        r2 = await _call(client, sid, "export_txt", {"filename": "dup.txt", "content": "two"})
        assert (GEN_DIR / "dup.txt").read_text(encoding="utf-8") == "one"
        assert (GEN_DIR / "dup-2.txt").read_text(encoding="utf-8") == "two"
        assert "dup-2.txt" in _text(r2)

        # --- правка docx ---
        await _call(
            client,
            sid,
            "create_docx",
            {
                "filename": "ed-src.docx",
                "title": "Заголовок",
                "paragraphs": ["старый текст"],
            },
        )
        r = await _call(
            client,
            sid,
            "edit_docx",
            {
                "source_file": "ed-src.docx",
                "filename": "ed-out.docx",
                "replacements": [{"old": "старый", "new": "новый"}],
            },
        )
        assert not r.get("isError"), _text(r)
        d = docx.Document(GEN_DIR / "ed-out.docx")
        full = "\n".join(p.text for p in d.paragraphs)
        assert "новый текст" in full and "старый текст" not in full

        # --- правка txt (append — конкатенация без разделителя) ---
        await _call(client, sid, "export_txt", {"filename": "notes.txt", "content": "строка1"})
        r = await _call(
            client,
            sid,
            "edit_txt",
            {
                "source_file": "notes.txt",
                "filename": "notes-out.txt",
                "append": "\nстрока2",
            },
        )
        assert not r.get("isError"), _text(r)
        assert (GEN_DIR / "notes-out.txt").read_text(encoding="utf-8") == "строка1\nстрока2"

        # --- ошибки: нет источника / два источника ---
        r = await _call(client, sid, "edit_docx", {"source_file": "no-such.docx"})
        assert r.get("isError") is True, _text(r)

        import base64

        await _call(client, sid, "export_txt", {"filename": "two-src.txt", "content": "x"})
        r = await _call(
            client,
            sid,
            "edit_txt",
            {
                "source_file": "two-src.txt",
                "content_base64": base64.b64encode(b"y").decode(),
            },
        )
        assert r.get("isError") is True, _text(r)


async def test_download_link_valid():
    (GEN_DIR / "link.txt").write_text("secret", encoding="utf-8")
    exp = int(time.time()) + 3600
    token = docgen.make_token("link.txt", exp)
    async with _client() as client:
        resp = await client.get(f"/gen/link.txt?exp={exp}&token={token}")
    assert resp.status_code == 200
    assert resp.text == "secret"


async def test_download_link_forged_token():
    (GEN_DIR / "link2.txt").write_text("secret", encoding="utf-8")
    exp = int(time.time()) + 3600
    forged = docgen.make_token("other.txt", exp)  # токен для другого имени
    async with _client() as client:
        resp = await client.get(f"/gen/link2.txt?exp={exp}&token={forged}")
    assert resp.status_code == 403


async def test_download_link_expired():
    (GEN_DIR / "link3.txt").write_text("secret", encoding="utf-8")
    exp = int(time.time()) - 60
    token = docgen.make_token("link3.txt", exp)  # токен верный, но срок истёк
    async with _client() as client:
        resp = await client.get(f"/gen/link3.txt?exp={exp}&token={token}")
    assert resp.status_code == 403


async def test_download_link_missing_token():
    (GEN_DIR / "link4.txt").write_text("secret", encoding="utf-8")
    exp = int(time.time()) + 3600
    async with _client() as client:
        resp = await client.get(f"/gen/link4.txt?exp={exp}")
    assert resp.status_code == 403


async def test_download_bad_name_rejected():
    """Имя вне SAFE_NAME_RE (точка в начале) — 403, даже с валидным токеном."""
    exp = int(time.time()) + 3600
    token = docgen.make_token(".hidden.txt", exp)
    async with _client() as client:
        resp = await client.get(f"/gen/.hidden.txt?exp={exp}&token={token}")
    assert resp.status_code == 403
