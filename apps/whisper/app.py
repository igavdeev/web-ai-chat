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
import tempfile
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from faster_whisper import BatchedInferencePipeline, WhisperModel
from servicekit import ServiceState, health_response, load_on_startup

MODEL = os.getenv("WHISPER_MODEL", "/models/large-v3-turbo")
DEVICE = os.getenv("WHISPER_DEVICE", "cuda")
COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "float16")
LANGUAGE = os.getenv("WHISPER_LANGUAGE", "ru")  # пустая строка = автоопределение
BATCH_SIZE = int(os.getenv("WHISPER_BATCH_SIZE", "8"))
VAD_FILTER = os.getenv("WHISPER_VAD_FILTER", "true").lower() in ("1", "true", "yes")
MODEL_DIR = os.getenv("WHISPER_MODEL_DIR", "/models")
# Лимит загрузки (по образцу docgen): без него произвольный multipart-поток
# мог бы заполнить tmpfs/диск до записи temp-файла транскрипции
MAX_UPLOAD_BYTES = int(os.getenv("WHISPER_MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("whisper")

# Типизированное состояние (D3 плана улучшений): флаг готовности, текст
# ошибки загрузки и модель; каркас lifespan/health — общий servicekit (C2).
_state = ServiceState()


def _load():
    log.info("loading model %s device=%s compute_type=%s", MODEL, DEVICE, COMPUTE_TYPE)
    model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE_TYPE, download_root=MODEL_DIR)
    return BatchedInferencePipeline(model)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Загрузка при старте: /health отвечает 200 только когда модель готова —
    # llama-swap держит старт до прохождения checkEndpoint, запросы не теряются.
    # Ошибка загрузки не роняет процесс: /health и транскрибация ответят 503
    # с причиной (деградация, каркас servicekit).
    async with load_on_startup(_state, _load, "модель whisper", log):
        yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    return health_response(_state, model=MODEL, device=DEVICE)


@app.post("/v1/audio/transcriptions")
def transcriptions(
    file: UploadFile = File(...),
    # Единственная модель; поле принимается ради совместимости с API OpenAI
    model: str = Form(None),
    language: str = Form(None),
    response_format: str = Form("json"),
    # Дефолт 0.0, а не None: BatchedInferencePipeline передаёт temperature в
    # ctranslate2.generate(sampling_temperature=...), а 4.8.5 отвергает None
    # (TypeError). При beam_size=5 температура на результат не влияет.
    temperature: float = Form(0.0),
    beam_size: int = Form(None),
):
    if not _state.ready:
        raise HTTPException(status_code=503, detail=_state.error or "loading")
    # response_format проверяется до транскрипции: заведомо неверный формат
    # не должен тратить время GPU (иначе 400 приходит после полной обработки)
    if response_format not in ("text", "json", "verbose_json"):
        raise HTTPException(status_code=400, detail=f"unsupported response_format: {response_format}")

    # Проверка до записи temp-файла: starlette уже знает размер части multipart
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"file too large: {file.size} > {MAX_UPLOAD_BYTES} bytes",
        )
    lang = (language or LANGUAGE or "").strip() or None
    suffix = os.path.splitext(file.filename or "")[1] or ".audio"
    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            path = tmp.name  # имя фиксируем сразу — finally удалит и при 413
            written = 0
            while chunk := file.file.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"file too large: > {MAX_UPLOAD_BYTES} bytes",
                    )
                tmp.write(chunk)
        segments, info = _state.model.transcribe(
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
        if path:
            os.unlink(path)

    log.info(
        "transcribed %s: lang=%s p=%.2f chars=%d", file.filename, info.language, info.language_probability, len(text)
    )
    if response_format == "text":
        return PlainTextResponse(text)
    body = {"text": text}
    if response_format == "verbose_json":
        body["task"] = "transcribe"
        body["language"] = info.language
        body["duration"] = info.duration
        body["segments"] = [{"id": i, "start": s.start, "end": s.end, "text": s.text} for i, s in enumerate(seg_list)]
    return JSONResponse(body)
