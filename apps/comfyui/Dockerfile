# ComfyUI — генерация изображений (этап 30 PLAN.md).
# Официального готового образа в Docker Hub нет (организация comfyui содержит
# только base/3d/mbg; base — от 2024-03), и официального Dockerfile в репозитории
# ComfyUI нет — поэтому локальная сборка из официального исходника под тегом
# v0.50.0 (резервный путь плана). Исходник закреплён тегом v0.50.0; итоговый
# образ фиксируется по тегу web-ai-chat-comfyui:1.0 (дайджест — в PLAN.md).
# Изоляция: только сеть ai; порт 8188 наружу НЕ публикуется (в ComfyUI нет
# аутентификации); данные — ./data/comfyui на хосте.
#
# Многоуровневая сборка (C4): компилятор и git остаются в builder-стадии,
# в итоговый образ попадают только рантайм-библиотеки и установленные
# python-пакеты. Инструкции builder-стадии сохранены побайтово прежними —
# слои pip-установки переиспользуют кэш предыдущей сборки.
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# git — клонирование исходника; libgl1/libglib2.0-0 — OpenGL (kornia, PyOpenGL)
# и Pillow; build-essential — сборка колёс для пакетов без бинарных версий.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git libgl1 libglib2.0-0 build-essential \
    && rm -rf /var/lib/apt/lists/*

# Официальный исходник ComfyUI под фиксированным тегом (воспроизводимость).
RUN git clone --branch v0.50.0 --depth 1 \
        https://github.com/comfyanonymous/ComfyUI.git /comfyui

WORKDIR /comfyui

# Зависимости, включая torch (CUDA-сборка для Linux — версия по умолчанию с PyPI).
RUN pip install --no-cache-dir -r requirements.txt

# Кастомная нода city96/ComfyUI-GGUF — чтение GGUF-квантованных чекпоинтов
# (Flux.1-schnell Q8; fp16-чекпоинт 23.8 ГБ не помещается в 24 ГБ VRAM).
# Закреплена на стабильном коммите ветки stable (воспроизводимость).
RUN git clone --depth 1 --branch stable \
        https://github.com/city96/ComfyUI-GGUF.git custom_nodes/ComfyUI-GGUF \
    && git -C custom_nodes/ComfyUI-GGUF checkout \
        c09b4b799b44efcc69d3b13ff1acad5a882c0d62 \
    && pip install --no-cache-dir -r custom_nodes/ComfyUI-GGUF/requirements.txt

# ---------------------------------------------------------------------------
# Итоговый образ: без git и build-essential, только рантайм-библиотеки.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libgl1/libglib2.0-0 — OpenGL (kornia, PyOpenGL) и Pillow в рантайме.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Установленные пакеты и консольные скрипты — из builder-стадии (тот же
# python 3.12, пути совпадают). Ownership root не меняем: pip-пакеты в
# рантайме не пишутся (PYTHONDONTWRITEBYTECODE=1), конвенция прежняя.
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY --from=builder /comfyui /comfyui
# CMD использует относительный путь main.py — рабочий каталог обязателен
WORKDIR /comfyui

# Не-root пользователь uid 1000 — совпадает с пользователем хоста igavdeev,
# поэтому bind mount ./data/comfyui/{models,input,output,user} доступен записи
# (cap_drop ALL убирает CAP_DAC_OVERRIDE, поэтому root в контейнере не может
# писать в каталоги хоста; конвенция как у docgen).
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin comfyui
# /comfyui (исходники) — тоже uid 1000: ComfyUI создаёт подкаталог temp/ внутри
# базового каталога, а также может писать user/ и служебные файлы.
RUN chown -R comfyui:comfyui /comfyui
ENV HOME=/home/comfyui
USER comfyui

EXPOSE 8188

CMD ["python", "main.py", "--listen", "0.0.0.0", "--port", "8188"]