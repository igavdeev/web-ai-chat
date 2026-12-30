# tts — сервис синтеза речи.
# Образ собирается локально из корневого контекста репозитория
# (docker compose build tts; общий каркас apps/common/servicekit.py,
# исключения — корневой .dockerignore) и закрепляется по ID образа;
# снимок зависимостей — apps/tts/requirements.lock.txt.
# Модель голоса в образ не запекается: монтируется из data/tts/ только для
# чтения (TTS_MODEL_DIR=/models); в рантайме ничего не скачивается.
# Проверено: piper-tts 1.9.2 + onnxruntime 1.32 импортируются на голом
# python:3.12-slim, дополнительных системных пакетов не требуется.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY apps/tts/requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r requirements.lock.txt

# Общий каркас сервисов (servicekit) — верхним модулем.
COPY apps/common/servicekit.py /app/servicekit.py
COPY apps/tts/app.py /app/app.py

# Не-root пользователь с uid 1000 — тот же шаблон, что у docgen; модель
# смонтирована только для чтения, запись в файловую систему не нужна.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin tts
USER tts

EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]