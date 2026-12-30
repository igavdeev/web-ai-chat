"""tts — сервис синтеза речи (этап 24 PLAN.md).

OpenAI-совместимый API поверх Piper (голос ru_RU-dmitri-medium):
POST /v1/audio/speech ({model, voice, input} -> WAV-байты),
GET /v1/models, GET /v1/voices, GET /health.
OWUI 0.14.3 подтягивает списки моделей и голосов с {base}/audio/models
и {base}/audio/voices (routers/audio/__init__.py: get_available_models /
get_available_voices), поэтому для них продублированы алиасы /v1/audio/*.
Голосовая модель монтируется из data/tts/ только для чтения (TTS_MODEL_DIR);
в рантайме ничего не скачивается.

Каркас lifespan/health — общий servicekit (C2 плана улучшений): отсутствующая
модель больше не роняет старт (RuntimeError), а деградирует сервис — /health
и /v1/audio/speech отвечают 503 с причиной, контейнер остаётся жив и
диагностируем.
"""

import io
import logging
import os
import threading
import wave
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from piper_tts import PiperVoice
from pydantic import BaseModel
from servicekit import ServiceState, health_response, load_on_startup

MODEL_DIR = os.getenv("TTS_MODEL_DIR", "/models")
MAX_INPUT_CHARS = int(os.getenv("TTS_MAX_INPUT_CHARS", "20000"))

# Единственный русский голос в репозитории rhasspy/piper-voices (этап 23);
# модель и голос — одно имя файла в TTS_MODEL_DIR.
VOICE_ID = "ru_RU-dmitri-medium"
VOICE_NAME = "Dmitri (ru_RU)"
MODEL_ID = VOICE_ID

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("tts")

# Типизированное состояние и каркас загрузки (D3/C2: servicekit в apps/common).
_state = ServiceState()
# Синтез сериализуется: одна генерация за раз (лимиты конкурентности —
# этап 27; для одного пользователя последовательной обработки достаточно).
_synth_lock = threading.Lock()


def _load_voice() -> PiperVoice:
    path = os.path.join(MODEL_DIR, f"{VOICE_ID}.onnx")
    if not os.path.exists(path):
        raise RuntimeError(
            f"Модель голоса не найдена: {path} "
            "(ожидаемо монтирование data/tts/:/models:ro; контрольная сумма — в PLAN.md, этап 24)"
        )
    return PiperVoice.load(path)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ошибка загрузки не роняет процесс: /health и синтез ответят 503
    # с причиной, контейнер останется жив для диагностики (деградация, C2).
    async with load_on_startup(_state, _load_voice, "модель голоса", log):
        yield


app = FastAPI(title="tts", version="1.0", lifespan=lifespan)


def _models() -> list[dict]:
    return [{"id": MODEL_ID, "object": "model", "owned_by": "piper"}]


def _voices() -> list[dict]:
    return [{"id": VOICE_ID, "name": VOICE_NAME, "locale": "ru-RU"}]


@app.get("/health")
def health():
    return health_response(_state, model=MODEL_ID, voice=VOICE_ID)


@app.get("/v1/models")
def v1_models() -> dict:
    # Формат OpenAI; OWUI разбирает его в запасной ветке /models.
    return {"object": "list", "data": _models()}


@app.get("/v1/audio/models")
def v1_audio_models() -> dict:
    # Основной путь OWUI 0.14.3: data.get('models', []).
    return {"models": _models()}


@app.get("/v1/voices")
def v1_voices() -> dict:
    return {"voices": _voices()}


@app.get("/v1/audio/voices")
def v1_audio_voices() -> dict:
    # Основной путь OWUI 0.14.3: {v['id']: v['name'] for v in data['voices']}.
    return {"voices": _voices()}


class SpeechRequest(BaseModel):
    model: str
    input: str
    voice: str | None = None
    response_format: str | None = None


@app.post("/v1/audio/speech")
def audio_speech(req: SpeechRequest) -> Response:
    if req.model != MODEL_ID:
        raise HTTPException(400, f"Unknown model: {req.model!r} (ожидался {MODEL_ID!r})")
    voice = req.voice or VOICE_ID
    if voice != VOICE_ID:
        raise HTTPException(400, f"Unknown voice: {voice!r} (ожидался {VOICE_ID!r})")
    fmt = req.response_format or "wav"
    if fmt != "wav":
        # Piper умеет только PCM/WAV; перекодирование в mp3 делает OWUI
        # (transcode_audio_to_mp3), формат клиенту не нужен.
        raise HTTPException(400, f"Unsupported response_format: {fmt!r} (поддерживается wav)")
    text = req.input.strip()
    if not text:
        raise HTTPException(400, "input is empty")
    if len(text) > MAX_INPUT_CHARS:
        raise HTTPException(400, f"input too long: {len(text)} > {MAX_INPUT_CHARS}")

    if _state.model is None:
        # Деградация (C2): при ошибке загрузки lifespan не роняет процесс,
        # модель остаётся None — 503 с причиной вместо 500 (и на случай
        # прямого вызова функции в обход жизненного цикла).
        raise HTTPException(503, _state.error or "voice model is not loaded")

    buf = io.BytesIO()
    with _synth_lock, wave.open(buf, "wb") as wf:
        _state.model.synthesize_wav(text, wf)
    return Response(content=buf.getvalue(), media_type="audio/wav")
