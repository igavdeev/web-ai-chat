"""Смоук-тесты tts (PLAN E1): валидация входных данных и синтез с фейковым
голосом (piper-tts подменён заглушкой в conftest; модель не загружается).

Порядок проверок в audio_speech: модель → голос → формат → пустой ввод →
лимит символов → загрузка голоса. Все ветки достижимы без Piper.
"""

import io
import wave

import httpx
import pytest

from conftest import tts

BASE_URL = "http://testserver"


class FakeVoice:
    """Имитирует PiperVoice.synthesize_wav: пишет PCM в wave-объект."""

    def synthesize_wav(self, text: str, wf) -> None:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)  # 0.1 с тишины


@pytest.fixture
def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=tts.app), base_url=BASE_URL
    )


def speech(**overrides):
    payload = {"model": tts.MODEL_ID, "input": "привет"}
    payload.update(overrides)
    return payload


async def test_speech_unknown_model(client):
    resp = await client.post("/v1/audio/speech", json=speech(model="other"))
    assert resp.status_code == 400
    assert "Unknown model" in resp.text


async def test_speech_unknown_voice(client):
    resp = await client.post("/v1/audio/speech", json=speech(voice="en_US-fake"))
    assert resp.status_code == 400
    assert "Unknown voice" in resp.text


async def test_speech_unsupported_format(client):
    resp = await client.post("/v1/audio/speech", json=speech(response_format="mp3"))
    assert resp.status_code == 400
    assert "response_format" in resp.text


async def test_speech_empty_input(client):
    resp = await client.post("/v1/audio/speech", json=speech(input="   "))
    assert resp.status_code == 400
    assert "empty" in resp.text


async def test_speech_too_long_input(client):
    resp = await client.post("/v1/audio/speech", json=speech(input="x" * (tts.MAX_INPUT_CHARS + 1)))
    assert resp.status_code == 400
    assert "too long" in resp.text


async def test_speech_model_not_loaded(client):
    """Валидный запрос, но голос не загружен (lifespan не выполнялся) — 503."""
    resp = await client.post("/v1/audio/speech", json=speech())
    assert resp.status_code == 503


async def test_speech_ok_wav(client, monkeypatch):
    monkeypatch.setattr(tts, "_voice", FakeVoice())
    resp = await client.post("/v1/audio/speech", json=speech())
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(resp.content), "rb") as wf:
        assert wf.getnframes() == 1600
        assert wf.getframerate() == 16000


async def test_models_and_voices_lists(client):
    """Списки моделей/голосов отдают корректные id без загруженной модели."""
    r1 = await client.get("/v1/models")
    r2 = await client.get("/v1/voices")
    assert r1.status_code == 200 and r1.json()["data"][0]["id"] == tts.MODEL_ID
    assert r2.status_code == 200 and r2.json()["voices"][0]["id"] == tts.VOICE_ID