"""Смоук-тесты whisper (PLAN E1): /health, валидация (400/413/422/503) и
транскрибация с заглушкой модели (faster-whisper подменён в conftest).

Модель не загружается: состояние _state выставляется напрямую. Проверки
response_format и лимита размера идут до обращения к модели — их и покрываем,
плюс успешный путь с фейковым «распознаванием».
"""

import httpx
import pytest

from conftest import TMP_TMP_DIR, whisper

BASE_URL = "http://testserver"


class FakeInfo:
    language = "ru"
    language_probability = 0.9
    duration = 1.0


class FakeSeg:
    def __init__(self, text):
        self.text = text
        self.start = 0.0
        self.end = 1.0


class FakeModel:
    def __init__(self):
        self.calls = []

    def transcribe(self, path, **kwargs):
        self.calls.append((path, kwargs))
        return iter([FakeSeg("привет мир")]), FakeInfo()


@pytest.fixture
def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=whisper.app), base_url=BASE_URL
    )


@pytest.fixture
def ready_model():
    model = FakeModel()
    whisper._state.update(model=model, ready=True, error=None)
    yield model
    whisper._state.update(model=None, ready=False, error=None)


def post_transcriptions(client, file_bytes, filename="test.wav", **form):
    """Multipart-запрос: файл отдельно, поля формы отдельно (иначе поля уехали
    бы в files= и сервер получил бы их как файлы — 422)."""
    return client.post(
        "/v1/audio/transcriptions",
        files={"file": (filename, file_bytes, "audio/wav")},
        data=form,
    )


async def test_health_not_ready(client):
    resp = await client.get("/health")
    assert resp.status_code == 503


async def test_health_ready(client, ready_model):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_transcribe_not_ready(client):
    resp = await post_transcriptions(client, b"data")
    assert resp.status_code == 503


async def test_transcribe_bad_format(client, ready_model):
    """A4: неверный response_format — 400 до транскрипции (модель не трогали)."""
    resp = await post_transcriptions(client, b"data", response_format="mp3")
    assert resp.status_code == 400
    assert "mp3" in resp.text
    assert ready_model.calls == []


async def test_transcribe_no_file(client, ready_model):
    resp = await client.post(
        "/v1/audio/transcriptions", data={"response_format": "text"}
    )
    assert resp.status_code == 422


async def test_transcribe_too_large(client, ready_model):
    """Лимит 10 МБ: 12 МБ → 413 (пре-чек по UploadFile.size или потоковый)."""
    limit = whisper.MAX_UPLOAD_BYTES
    blob = b"\x00" * (limit + 2 * 1024 * 1024)
    resp = await post_transcriptions(client, blob, "big.wav")
    assert resp.status_code == 413
    assert "too large" in resp.text


async def test_transcribe_ok_text(client, ready_model):
    resp = await post_transcriptions(
        client, b"RIFFdata", "a.wav", response_format="text"
    )
    assert resp.status_code == 200
    assert resp.text == "привет мир"


async def test_transcribe_ok_json(client, ready_model):
    resp = await post_transcriptions(
        client, b"RIFFdata", "a.wav", response_format="json"
    )
    assert resp.status_code == 200
    assert resp.json() == {"text": "привет мир"}


async def test_transcribe_ok_verbose_json(client, ready_model):
    resp = await post_transcriptions(
        client, b"RIFFdata", "a.wav", response_format="verbose_json"
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["text"] == "привет мир"
    assert body["language"] == "ru"
    assert body["duration"] == 1.0
    assert body["segments"]


async def test_temp_file_cleaned_after_413(client, ready_model):
    """После 413 temp-файл не остаётся (finally удалит при любом исходе)."""
    before = set(TMP_TMP_DIR.iterdir())
    limit = whisper.MAX_UPLOAD_BYTES
    blob = b"\x00" * (limit + 1024 * 1024)
    resp = await post_transcriptions(client, blob, "big2.wav")
    assert resp.status_code == 413
    after = set(TMP_TMP_DIR.iterdir())
    assert after == before