# tts — сервис синтеза речи (этап 24 PLAN.md).
# Образ собирается локально из контекста ./apps/tts и закрепляется по ID образа
# (см. запись этапа 24 в PLAN.md); снимок зависимостей — requirements.lock.txt.
# Модель голоса в образ не запекается: монтируется из data/tts/ только для
# чтения (TTS_MODEL_DIR=/models); в рантайме ничего не скачивается.
# Проверено: piper-tts 1.9.2 + onnxruntime 1.32 импортируются на голом
# python:3.12-slim, дополнительных системных пакетов не требуется.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r requirements.lock.txt

COPY app.py /app/app.py

# Не-root пользователь с uid 1000 — тот же шаблон, что у docgen; модель
# смонтирована только для чтения, запись в файловую систему не нужна.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin tts
USER tts

EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]