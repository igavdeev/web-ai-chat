# docgen — песочница генерации документов (этапы 18–19 PLAN.md).
# Образ собирается локально из корневого контекста репозитория
# (docker build -f apps/docgen/Dockerfile .; C2/D3: общий каркас
# apps/common/servicekit.py, исключения — корневой .dockerignore) и
# закрепляется по ID образа (см. запись этапа 19 в PLAN.md); снимок
# зависимостей — apps/docgen/requirements.lock.txt.
# Загрузки в сети на этапе выполнения не нужны: зависимости и шрифты запечены
# сюда при сборке; контейнер при этом не изолирован от сети — исходящий трафик
# на уровне сети не ограничен (план улучшений B2).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Шрифт DejaVu (юникод, кириллица) — для PDF-документов reportlab (этап 19).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY apps/docgen/requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r requirements.lock.txt

# Общий каркас сервисов (servicekit, C2/D3 плана улучшений) — верхним модулем.
COPY apps/common/servicekit.py /app/servicekit.py
COPY apps/docgen/docgen /app/docgen

# Не-root пользователь с uid 1000 — совпадает с пользователем хоста igavdeev,
# поэтому bind mount ./data/gen:/gen доступен записи для генерации файлов.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin docgen
USER docgen

EXPOSE 8090

CMD ["uvicorn", "docgen.server:app", "--host", "0.0.0.0", "--port", "8090"]