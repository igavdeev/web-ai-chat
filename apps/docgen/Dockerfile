# docgen — песочница генерации документов (этапы 18–19 PLAN.md).
# Образ собирается локально из контекста ./apps/docgen и закрепляется по ID образа
# (см. запись этапа 19 в PLAN.md); снимок зависимостей — requirements.lock.txt.
# Доступ в интернет не требуется на этапе выполнения: все зависимости и шрифты
# запечены сюда при сборке.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Шрифт DejaVu (юникод, кириллица) — для PDF-документов reportlab (этап 19).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r requirements.lock.txt

COPY docgen /app/docgen

# Не-root пользователь с uid 1000 — совпадает с пользователем хоста igavdeev,
# поэтому bind mount ./data/gen:/gen доступен записи для генерации файлов.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin docgen
USER docgen

EXPOSE 8090

CMD ["uvicorn", "docgen.server:app", "--host", "0.0.0.0", "--port", "8090"]