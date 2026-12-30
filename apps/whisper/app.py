# whisper — сервис транскрибации речи на GPU (этап 35 PLAN.md).
#
# OpenAI-совместимый эндпоинт POST /v1/audio/transcriptions (multipart: file,
# model, language, response_format) — именно такой запрос шлёт OWUI при
# audio.stt.engine=openai (routers/audio/__init__.py, _transcribe_openai).
# Модель large-v3-turbo (fp16) в GPU-контейнере под управлением llama-swap:
# swap выгружает чат-LLM на время транскрибации (VRAM-стена, RTX 3090 24 ГиБ).
#
# Язык: если запрос не несёт language, форсируется WHISPER_LANGUAGE (по
# умолчанию ru) — тот же механизм, что WHISPER_LANGUAGE у локального whisper
# в OWUI (этап 26: автоопределение на живом аудио иногда выбирает чужой язык).
#
# Долгие записи: BatchedInferencePipeline (пакетный вывод CTranslate2) и VAD-
# фильтр — пропускание тишины, выигрыш на длинных аудио с паузами.
import logging
import os
import shutil
import tempfile
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from faster_whisper import BatchedInferencePipeline, WhisperModel

MODEL = os.getenv("WHISPER_MODEL", "/models/large-v3-turbo")
DEVICE = os.getenv("WHISPER_DEVICE", "cuda")
COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "float16")
LANGUAGE = os.getenv("WHISPER_LANGUAGE", "ru")  # пустая строка = автоопределение
BATCH_SIZE = int(os.getenv("WHISPER_BATCH_SIZE", "8"))
VAD_FILTER = os.getenv("WHISPER_VAD_FILTER", "true").lower() in ("1", "true", "yes")
MODEL_DIR = os.getenv("WHISPER_MODEL_DIR", "/models")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("whisper")

_state = {"model": None, "ready": False, "error": None}


def _load() -> None:
    log.info("loading model %s device=%s compute_type=%s", MODEL, DEVICE, COMPUTE_TYPE)
    model = WhisperModel(
        MODEL, device=DEVICE, compute_type=COMPUTE_TYPE, download_root=MODEL_DIR
    )
    _state["model"] = BatchedInferencePipeline(model)
    _state["ready"] = True
    log.info("model loaded")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Загрузка при старте: /health отвечает 200 только когда модель готова —
    # llama-swap держит старт до прохождения checkEndpoint, запросы не теряются.
    try:
        _load()
    except Exception as exc:  # noqa: BLE001 — логируем и падаем в 503
        _state["error"] = str(exc)
        log.exception("model load failed")
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    if not _state["ready"]:
        raise HTTPException(status_code=503, detail=_state["error"] or "loading")
    return {"status": "ok", "model": MODEL, "device": DEVICE}


@app.post("/v1/audio/transcriptions")
def transcriptions(
    file: UploadFile = File(...),
    model: str = Form(None),  # noqa: ARG001 — единственная модель, поле принимается
    language: str = Form(None),
    response_format: str = Form("json"),
    # Дефолт 0.0, а не None: BatchedInferencePipeline передаёт temperature в
    # ctranslate2.generate(sampling_temperature=...), а 4.8.5 отвергает None
    # (TypeError). При beam_size=5 температура на результат не влияет.
    temperature: float = Form(0.0),
    beam_size: int = Form(None),
):
    if not _state["ready"]:
        raise HTTPException(status_code=503, detail=_state["error"] or "loading")
    # response_format проверяется до транскрипции: заведомо неверный формат
    # не должен тратить время GPU (иначе 400 приходит после полной обработки)
    if response_format not in ("text", "json", "verbose_json"):
        raise HTTPException(status_code=400, detail=f"unsupported response_format: {response_format}")

    lang = (language or LANGUAGE or "").strip() or None
    suffix = os.path.splitext(file.filename or "")[1] or ".audio"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        shutil.copyfileobj(file.file, tmp)
        path = tmp.name
    try:
        segments, info = _state["model"].transcribe(
            path,
            language=lang,
            batch_size=BATCH_SIZE,
            vad_filter=VAD_FILTER,
            beam_size=beam_size or 5,
            temperature=temperature,
        )
        seg_list = list(segments)  # генератор уже прочитан — материализуем сразу
        text = "".join(seg.text for seg in seg_list).strip()
    finally:
        os.unlink(path)

    log.info("transcribed %s: lang=%s p=%.2f chars=%d", file.filename, info.language, info.language_probability, len(text))
    if response_format == "text":
        return PlainTextResponse(text)
    body = {"text": text}
    if response_format == "verbose_json":
        body["task"] = "transcribe"
        body["language"] = info.language
        body["duration"] = info.duration
        body["segments"] = [
            {"id": i, "start": s.start, "end": s.end, "text": s.text}
            for i, s in enumerate(seg_list)
        ]
    return JSONResponse(body)