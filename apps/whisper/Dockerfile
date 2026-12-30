# whisper — транскрибация речи на GPU (этап 35 PLAN.md).
# Локальная сборка из корневого контекста репозитория
# (docker build -f apps/whisper/Dockerfile .; C2/D3: общий каркас
# apps/common/servicekit.py, исключения — корневой .dockerignore), образ
# закрепляется по тегу web-ai-chat-whisper:1.0; модель в образ не запекается — монтируется из
# data/whisper/models только для чтения (WHISPER_MODEL_DIR=/models), в
# рантайме ничего не скачивается (модель предзагружена один раз, см. PLAN.md).
# CUDA: колёса ctranslate2 CUDA не несут — cuBLAS и cuDNN 9 ставятся
# колёсами NVIDIA, каталоги их библиотек добавлены в LD_LIBRARY_PATH.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY apps/whisper/requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r requirements.lock.txt

# Общий каркас сервисов (servicekit, C2/D3 плана улучшений) — верхним модулем.
COPY apps/common/servicekit.py /app/servicekit.py
COPY apps/whisper/app.py /app/app.py

# Не-root пользователь с uid 1000 — тот же шаблон, что у tts/docgen/comfyui.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin whisper
USER whisper

ENV HOME=/home/whisper \
    LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib

EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]