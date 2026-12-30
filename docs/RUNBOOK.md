# RUNBOOK: Open WebUI + локальная модель

Рабочий каталог: `~/projects/web-ai-chat`. Фактическая сборка описана в
`docs/ARCHITECTURE.md`. История решений и этапов — в `docs/PLAN.md`.

## 1. Запуск и остановка

Автозапуск при загрузке хоста включён. У всех сервисов политика
`restart: unless-stopped`. Docker-демон тоже включён в автозапуск:
`systemctl is-enabled docker` возвращает enabled. Контейнеры, которые
остановили вручную до выключения, автоматически не поднимаются — запусти их
командой ниже.

Учти нюанс перезагрузки. Условие `depends_on: service_healthy` работает только
для команды `docker compose up`. Демон поднимает контейнеры параллельно.
Поэтому open-webui может кратковременно перезапускаться, пока postgres,
valkey, searxng, docling и tts проходят healthcheck. Затем он стабилизируется
сам.

Исключение — llama-swap. Его системный юнит
`/etc/systemd/system/llama-swap.service` тоже включён в автозапуск.
Управление: `systemctl start|stop|restart|status llama-swap`. Логи:
`journalctl -u llama-swap`.

```bash
cd ~/projects/web-ai-chat
docker compose up -d              # запуск; open-webui ждёт healthy у postgres/valkey/searxng/docling/tts (~20–60 с, docling — до ~90 с)
docker compose ps                 # healthcheck-статусы всех 8 сервисов
docker compose logs -f open-webui # логи веб-части
docker compose down               # остановка (данные в ./data сохраняются)
```

Полный цикл `down` → `up` историю не теряет (проверено этапом 5).

Зависимость от llama-swap (с 2026-12-24, `docs/PLAN-llama-swap.md`). Чат
отвечает только пока активен `llama-swap.service` и слушает `127.0.0.1:9931`.
Модели не прогреваются заранее: хук preload отключён в
`~/projects/llama.cpp-launcher/config/llama-swap.yaml`. Модель стартует по
первому запросу, и этот запрос будет медленным — холодный старт. Стек от
отсутствия llama-swap не падает, но запросы к модели вернут ошибку. cc-proxy
и GPU-монитор нужны для Claude Code. В стек они не входят: их поднимает на
хосте `llama-router.sh proxy start` (`~/projects/llama.cpp-launcher`).
`llm-relay` (nginx в host-сети) входит в compose и поднимается вместе со стеком.

Конфигурация моделей — `~/projects/llama.cpp-launcher/config/llama-swap.yaml`
(вне проекта); бинарник — `~/projects/llama.cpp-launcher/bin/llama-swap`.
После правки конфига выполни три шага:

1. Проверь конфиг: `bin/llama-swap -config config/llama-swap.yaml -validate`
   из каталога `~/projects/llama.cpp-launcher`.
2. Примени изменения: `sudo systemctl restart llama-swap`.
3. Убедись в логе: `journalctl -u llama-swap`.

ВНИМАНИЕ: llama-роутер (`llama-router.sh start`) и llama-swap используют одну
видеокарту и порт `127.0.0.1:9931`. Не запускай их одновременно. Миграция
завершена 2026-12-24, роутер выведен из работы. Запуск роутера — это откат
(см. `docs/PLAN-llama-swap.md`, «Механизм отката»).

## 2. Доступ

- Браузер: `https://192.168.10.10`. Цепочка: Caddy на хосте → `127.0.0.1:3000`
  → контейнер. Сертификат самоподписанный (`/etc/caddy/dell-desktop.pem` +
  `dell-desktop.key`, действует до 29.12.2027). Браузер покажет предупреждение,
  пока корень не добавлен в доверенные.
- Прямой локальный адрес: `http://127.0.0.1:3000` (только с хоста, привязка к
  loopback).
- Админ-API для скриптов: заголовок `Authorization: Bearer $OWUI_API_KEY`
  (значение в `.env`). Пример:
  `curl -sk -H "Authorization: Bearer $(grep ^OWUI_API_KEY .env | cut -d= -f2)" https://192.168.10.10/api/v1/chats/`

## 3. Песочница docgen (генерация документов)

- Сборка и обновление образа:

```bash
cd ~/projects/web-ai-chat
BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker compose build docgen && docker compose up -d docgen
```

  Образ `web-ai-chat-docgen:1.0` собирается из корневого контекста репозитория
  (dockerfile `apps/docgen/Dockerfile`). Общий каркас —
  `apps/common/servicekit.py`, исключения — корневой `.dockerignore` (C2/D3
  плана улучшений). Зависимости закреплены в
  `apps/docgen/requirements.lock.txt`. Интернет на этапе выполнения не нужен.

  Текущий закреплённый ID образа:
  `sha256:d6b5c859c3df653dc6f8d8a72c6979512cc130511d80db9c005e3be13d7baac3`.
  Пересборка 30.12.2026: B2 — честные докстринги. Состав слоёв не менялся с
  предыдущей пересборки того же дня `sha256:8bd8993930a3...` (D1/C2). Ещё
  ранее — `sha256:c46791855abe...` (этап 34).

  Важно: BuildKit по умолчанию добавляет attestation-манифесты provenance.
  Из-за них ID образа меняется при каждой пересборке, даже с полностью
  закэшированными слоями. Префикс `BUILDX_NO_DEFAULT_ATTESTATIONS=1` делает ID
  воспроизводимым. Проверено: `docker compose build` и `docker build` — два
  запуска подряд дали один и тот же ID. То же применимо к пересборке
  tts/whisper/comfyui, если нужно сохранить закреплённый ID стабильным.

- Правка существующих документов (этап 34, 2026-12-29). Инструменты:
  `edit_docx`, `edit_xlsx`, `edit_pptx`, `edit_pdf`, `edit_txt`. Вход —
  существующий файл параметром (base64, лимит 10 МБ) либо путь в `/gen`
  (bind `data/gen` на хосте). Результат сохраняется рядом как
  `<имя>-edited.<расширение>` и отдаётся по подписанной ссылке. Ограничения
  `edit_pdf` (pypdf): содержательная правка текста недоступна. Доступны
  метаданные, поворот/извлечение страниц и текстовый overlay. Слияние PDF не
  реализовано.

- Ссылки на скачивание живут 24 ч (`exp` в URL). После смены `DOCGEN_SIGNING_KEY`
  в `.env` старые ссылки становятся недействительны (403). Перегенерируй файл
  повторным вызовом инструмента в чате.

- Чистка `data/gen`: автоматическая — раз в час удаляются файлы старше 24 ч.
  Вручную: `rm data/gen/<файл>` либо
  `find data/gen -type f -mmin +1440 -delete`. В каталоге только результаты
  генерации. Пользовательские файлы сюда не клади.

- Регистрация MCP-сервера хранится в БД (таблица `config`, ключ
  `tool_server.connections`). Она восстанавливается из pg_dump — повторная
  регистрация не нужна.

- Живость: `curl -s http://127.0.0.1:8090/health`.

## 4. Синтез речи (tts)

- Сборка и обновление образа:

```bash
cd ~/projects/web-ai-chat
docker compose build tts && docker compose up -d tts
```

  Образ `web-ai-chat-tts:1.0` собирается из корневого контекста репозитория
  (dockerfile `apps/tts/Dockerfile`). Общий каркас —
  `apps/common/servicekit.py` (C2/D3). Зависимости закреплены в
  `apps/tts/requirements.lock.txt` (`piper-tts==1.9.2`). Модель голоса
  `data/tts/` (~61 МБ, `ru_RU-dmitri-medium`) скачана заранее и монтируется
  только для чтения. При потере скачай её заново с HuggingFace (каталог
  `rhasspy/piper-voices`); контрольные суммы зафиксированы в `docs/PLAN.md`
  (этап 24). Отсутствующая модель не роняет старт (C2): `/health` и
  `/v1/audio/speech` отвечают 503 с причиной в теле, контейнер остаётся жив
  для диагностики.

- Живость: порты наружу не публикуются, поэтому проверяй изнутри контейнера:

```bash
docker compose exec -T tts python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read().decode())"
```

  Внешняя проверка сквозным запросом: кнопка «динамик» под сообщением в чате
  (OWUI → `POST /api/v1/audio/speech` → сервис `tts`).

- Настройки озвучивания хранятся в БД (таблица `config`):
  `audio.tts.engine=openai`,
  `audio.tts.openai.api_base_url=http://tts:8000/v1`,
  `audio.tts.model=audio.tts.voice=ru_RU-dmitri-medium`. Смена значений —
  админка → Настройки → Аудио. Ключ API — заглушка, сервис его не проверяет.

- Лимиты: длина входного текста ограничена `TTS_MAX_INPUT_CHARS` (по умолчанию
  20000 знаков; при превышении — 400). Конкурентность — одна генерация за раз
  (один воркер uvicorn + блокировка). Параллельные запросы сериализуются, не
  падают.

- Чистка кэша озвучивания: OWUI кладёт mp3 в
  `data/openwebui/cache/audio/speech/` (`<sha256>.mp3` + `.json`) и сам его не
  чистит. Вручную:

```bash
docker compose exec -T open-webui sh -c 'rm -rf /app/backend/data/cache/audio/speech && mkdir -p /app/backend/data/cache/audio/speech'
```

  **Важно:** каталог обязательно пересоздавай после удаления. Он создаётся
  только при старте контейнера OWUI (`SPEECH_CACHE_DIR.mkdir` на уровне модуля,
  `routers/audio/__init__.py:79`). Если удалить каталог на живом контейнере,
  озвучивание сломается до перезапуска — с ошибкой ffmpeg `Error opening output
  ...: No such file or directory` (регрессия обнаружена 2026-12-22 при живой
  проверке UI после приёмки этапа 28). Файлы принадлежат root (создал контейнер
  OWUI) — удаляй только через контейнер, с хоста без sudo не получится. Кэш
  генерируется заново по мере прослушивания; удаление файлов безопасно.

## 5. Бэкап

Что сохранять:

| Что | Зачем |
|---|---|
| `pg_dump` базы `openwebui` | история чатов, пользователи, настройки, API-ключи |
| `data/openwebui/` (~889 МБ, в основном кэш эмбеддинг-модели `all-MiniLM-L6-v2`) | загруженные файлы + офлайн-модель; при `OFFLINE_MODE=true` без неё RAG не заработает |
| `.env` (chmod 600) | секреты и значения окружения |
| `config/searxng/` | настройки поиска |
| `docker-compose.yml`, `apps/` (relay + docgen + tts), `docs/` | описание сборки |

Конфигурация и юнит llama-swap в каталоге проекта не лежат (конфиг —
`~/projects/llama.cpp-launcher/config/llama-swap.yaml`, юнит —
`/etc/systemd/system/llama-swap.service`). В снимок ниже они включаются
отдельной строкой.

Каталоги `data/gen/` (сгенерированные документы) и `data/tts/` (модель голоса,
~61 МБ) в копию не включаются. `data/gen` — временные файлы: живут 24 ч, есть
автоочистка (раздел 3). `data/tts` скачивается заново с HuggingFace (раздел 4).

Разовый снимок:

```bash
cd ~/projects/web-ai-chat
mkdir -p backups/$(date +%F)
docker compose exec -T postgres pg_dump -U webui -d openwebui \
  | gzip > backups/$(date +%F)/openwebui.sql.gz
tar -czf backups/$(date +%F)/openwebui-data.tar.gz -C data openwebui
cp .env config/searxng/settings.yml backups/$(date +%F)/
cp ~/projects/llama.cpp-launcher/config/llama-swap.yaml /etc/systemd/system/llama-swap.service backups/$(date +%F)/
```

Бинарник `~/projects/llama.cpp-launcher/bin/llama-swap` в копию не входит (вне
каталога проекта). На новом хосте бери его из архива релиза (см.
`docs/PLAN-llama-swap.md`, этап 1).

Если `tar` падает с «Отказано в доступе» на файлах внутри
`data/openwebui/cache/` — часть кэша HF-моделей скачал контейнер от root (права
600, хосту не читается). Проверка:
`find data/openwebui ! -readable -type f`. Обход без sudo — выдай права через
контейнер OWUI (он работает от root):

```bash
docker compose exec -T open-webui chmod a+r /app/backend/data/cache/<путь-из-вывода-find>
```

Проверка бэкапа (выполнена 2026-12-21, этап 9): дамп развёрнут в отдельную
базу `openwebui_restore_test`. Число строк `chat`/`chat_message`/`user`/`config`
совпало с рабочей (2/4/1/433). Содержимое сообщений, включая ответ этапа 7
(~53 КБ), восстановлено без потерь. Тестовая база удалена. Рекомендуемая
периодичность: pg_dump — ежедневно (дамп сжатый ~1 МБ), `data/openwebui` — при
изменении загруженных файлов.

## 6. Восстановление

1. Поднять postgres: `docker compose up -d postgres` (остальное не нужно до
   проверки БД).
2. Создать базу и залить дамп:

```bash
docker compose exec -T postgres psql -U webui -d postgres \
  -c "CREATE DATABASE openwebui OWNER webui;"
gunzip -c backups/<дата>/openwebui.sql.gz \
  | docker compose exec -T postgres psql -U webui -d openwebui -v ON_ERROR_STOP=1
```

3. Вернуть каталоги: `data/openwebui` (распаковать `openwebui-data.tar.gz` в
   `data/`), `.env`, `config/searxng/`.
4. `docker compose up -d` — стек поднимется на восстановленных данных.
5. llama-swap: положи бинарник `~/projects/llama.cpp-launcher/bin/llama-swap`
   (из архива релиза, в бэкапе его нет). Восстанови конфиг
   `~/projects/llama.cpp-launcher/config/llama-swap.yaml` и юнит
   `/etc/systemd/system/llama-swap.service` (из снимка, раздел 5). Затем выполни
   `sudo systemctl enable --now llama-swap`. Перед этим убедиться, что
   llama-роутер остановлен: общий порт 9931. Проверка:
   `curl -s http://127.0.0.1:9931/health` → `OK`.
6. Строки-переопределения моделей OWUI нужны, если БД создана заново или дамп их
   не содержит (дамп 2026-12-24 их содержит). Пересоздай `qwen4-35b-a3b-ud-iq4-xs`
   и `qwen3-vl-8b` телами из `config/owui/models-overrides.json`
   (`POST /api/v1/models/create` с ключом администратора `OWUI_API_KEY`; поле
   `params` обязательно — без него 422). Затем обнови кэш моделей:
   `GET /api/models?refresh=true`. Без этих строк чат не позовёт VLM для видео
   и пропустит RAG-инъекцию файлов для `qwen4-35b-a3b-ud-iq4-xs`
   (ARCHITECTURE §12).

Valkey (`data/redis`) в восстановлении не участвует: это кэш и WebSocket-шина.
При потере содержимого он просто пересоздаётся.

## 7. Troubleshooting

| Симптом | Действие |
|---|---|
| `docker compose ps` — контейнер не healthy | Смотри `docker compose logs <сервис>`. У postgres/valkey/searxng есть healthcheck, у open-webui `start_period: 60s`. Подожди минуту после чистого старта |
| Чат отвечает ошибкой подключения к модели | Проверь swap: `systemctl status llama-swap`, `curl -s http://127.0.0.1:9931/health`, `curl -s http://127.0.0.1:9931/v1/models`. Затем relay: `docker compose exec open-webui python3 -c "import urllib.request; print(urllib.request.urlopen('http://host.docker.internal:9931/v1/models').read()[:200])"` |
| В чате нет инструментов поиска/анализа | В БД должно быть `web.search.enable=true` (админка → Настройки → Веб-поиск). Модель должна поддерживать tool calling |
| Модель в чате сменилась не на ту / долгий первый ответ | Смена модели в выпадающем списке = llama-swap: выгрузка текущей + загрузка новой (5–84 с в зависимости от модели — замеры в `docs/PLAN-llama-swap.md`, этап 3; кэш промптов сбрасывается). Верни активную модель вручную. Сервис общий с CLI-сессиями (cc-proxy) — переключение в чате влияет и на них |
| Загрузка аудио/видео не транскрибируется | С этапа 35 (2026-12-29) транскрибирует внешний GPU-контейнер `whisper` (раздел 10). В БД: `audio.stt.engine=openai`, `audio.stt.openai.api_base_url=http://host.docker.internal:9931/upstream/whisper/v1`, `audio.stt.supported_content_types = ["audio/*", "video/*"]`. Проверь: живость swap (`/running` — модель `whisper` стартует по запросу), контейнер `docker ps --filter name=web-ai-chat-whisper`, модель на месте (`data/whisper/models/large-v3-turbo`). Локальный whisper в OWUI (`data/openwebui/cache/whisper/models`, модель `small`) с этапа 35 не используется. Учти: для mp4 при `video_input=true` приоритет у кадрового пути (модель видит кадры), транскрипт внедряется для mkv/mp3 и других нетипичных для vision контейнеров |
| Транскрибация очень медленная / зависает на длинной записи | Таймауты цепочки: OWUI `AIOHTTP_CLIENT_TIMEOUT=3600` (compose, этап 35), релей 3600 с. Холодный старт whisper ~10–20 с (загрузка large-v3-turbo на GPU) + выгрузка/возврат LLM swap'ом. Скорость: large-v3-turbo fp16 на RTX 3090 — замеренный RTF ~0,07 (98 с аудио → 7 с; час аудио ≈ 4–5 мин), против ~0,33 у локального `small` на CPU |
| Ошибка вида «HF_HUB_OFFLINE» / модель не скачана | Контейнер работает в `OFFLINE_MODE=true` и в интернет не выйдет. Положи файлы в `data/openwebui/cache/` на хосте заранее |
| docling не healthy / документы не читаются | Первый старт до ~90 с; `docker compose logs docling`. В БД должно быть `rag.content_extraction_engine=docling`. Текст (.txt/.log и т.п.) читает встроенный загрузчик OWUI, не Docling |
| Генерация документов не срабатывает | Проверь живость: `curl -s http://127.0.0.1:8090/health`; `docker compose logs docgen`. Проверь регистрацию MCP-сервера в БД: `docker compose exec postgres psql -U webui -d openwebui -c "SELECT value FROM config WHERE key='tool_server.connections';"` |
| Ссылка `/gen/...` отдаёт 403 | Ссылка просрочена (24 ч) или изменён `DOCGEN_SIGNING_KEY`. Перегенерируй файл вызовом инструмента в чате (раздел 3) |
| Озвучивание не работает (нет mp3, ошибка воспроизведения) | Проверь `audio.tts.engine=openai` и `audio.tts.openai.api_base_url=http://tts:8000/v1` в таблице `config`; живость tts — раздел 4; `docker compose logs tts open-webui`. Если tts не healthy, а `/health` отвечает 503 — модель голоса не найдена в `data/tts/` (деградация C2: старт не падает, причина — в теле 503 и в логах контейнера). Проверь монтирование `./data/tts:/models:ro` и наличие `ru_RU-dmitri-medium.onnx`. Если в логах ffmpeg `Error opening output ... No such file or directory` — удалён каталог кэша речи, пересоздай `mkdir -p` (раздел 4) |
| Транскрипт не на русском / язык определён неверно | С этапа 35 язык форсирует сервер whisper: `WHISPER_LANGUAGE=ru` — дефолт образа `web-ai-chat-whisper:1.0` (применяется, когда запрос не несёт language). Env `WHISPER_LANGUAGE` у open-webui (этап 26) с этапом 35 не действует — сохранён для отката на локальный whisper |
| Caddy не проксирует | На хосте: `systemctl status caddy`, конфиг `/etc/caddy/Caddyfile`, лог `/var/log/caddy/chat.log` |
| При загрузке файла ошибка «File size should not exceed N MB» | Лимит OWUI хранится в БД: таблица `config`, ключ `rag.file.max_size` (МБ; перекрывает env `FILE_MAX_SIZE`). Правка: `docker compose exec postgres psql -U webui -d openwebui -c "UPDATE config SET value='500' WHERE key='rag.file.max_size';"` и `docker compose restart open-webui`. Цепочка потолков: OWUI 500 МБ (2026-12-29) → relay nginx `client_max_body_size 500m` (`apps/relay/nginx.conf`) → Caddy `request_body max_size 2GB` |
| Нужно сбросить пароль администратора | Через БД: `UPDATE "user" SET role='admin' WHERE email='…'` либо пересоздай первого пользователя при `ENABLE_SIGNUP=true` (временно, потом верни `false`) |
| Модель не стартует после смены варианта сборки llama.cpp | Пути к `llama-server` в `cmd` конфига swap абсолютные и не следуют за `build-variants.conf`: после `update-llama.cpp.sh --use` проверь `/home/igavdeev/projects/llama.cpp/build/bin/llama-server --version`; при расхождении поправь `cmd` в `~/projects/llama.cpp-launcher/config/llama-swap.yaml`, прогони `-validate` и `sudo systemctl restart llama-swap` |
| `upstream command exited prematurely` (500) при старте/смене модели в чате или CLI | VRAM занята: `nvidia-smi --query-compute-apps=pid,used_memory --format=csv` — если держит контейнер `web-ai-chat-comfyui`, запущенный мимо swap (раздел 9) — `docker stop web-ai-chat-comfyui`; если в swap загружена другая LLM — `POST /api/models/unload/<model_id>` (раздел 8) |
| Генерация изображений не работает | swap: `curl -s http://127.0.0.1:9931/running` — модель `comfyui` должна быть в конфиге (после правок — `-validate` и `sudo systemctl restart llama-swap`); OWUI: url подключения — `http://host.docker.internal:9931/upstream/comfyui` (таблица `config`, ключ `images.connections`); контейнер: `docker ps --filter name=web-ai-chat-comfyui`; подробности — раздел 9 |
| Контейнер comfyui не стартует / генерация обрывается | `docker logs web-ai-chat-comfyui` (пока контейнер жив); веса на месте — `data/comfyui/models/` (~18,2 ГБ); exit 137 — OOM-killer хоста (старая схема с загруженной LLM — раздел 9, примечание к замерам); VRAM держит другой процесс — `nvidia-smi --query-compute-apps=pid,used_memory --format=csv` |

## 8. Полезные команды

```bash
docker compose exec postgres psql -U webui -d openwebui          # psql в обёртке
docker compose exec valkey valkey-cli --no-auth-warning -a "$REDIS_PASSWORD" info keyspace
curl -sk https://192.168.10.10/healthz                            # живость через Caddy
curl -s http://127.0.0.1:8090/health                              # живость docgen
docker compose exec -T tts python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read().decode())"  # живость tts (порт не публикуется)
docker compose exec -T open-webui du -sh /app/backend/data/cache/audio/speech  # размер кэша озвучивания
ls -la data/gen/                                                  # сгенерированные файлы
docker compose exec open-webui du -sh /app/backend/data/*         # размер томов изнутри
systemctl status llama-swap                                      # состояние llama-swap (юнит, логи journalctl -u llama-swap)
curl -s http://127.0.0.1:9931/health                             # живость llama-swap
curl -s http://127.0.0.1:9931/running                            # какая модель в VRAM, состояние, ttl
curl -s -X POST http://127.0.0.1:9931/api/models/unload/<model_id>  # выгрузить модель, не ждать TTL
cd ~/projects/llama.cpp-launcher && bin/llama-swap -config config/llama-swap.yaml -validate  # проверка конфига перед рестартом swap
curl -s http://127.0.0.1:9931/v1/models | head -c 200                # smoke после рестарта swap: список моделей (загрузка модели — первый запрос чата, preload отключён)
curl -s http://127.0.0.1:9931/upstream/whisper/health                # живость whisper (модель стартует по запросу, раздел 10)
~/projects/llama.cpp-launcher/llama-router.sh proxy status        # cc-proxy + GPU-монитор (для Claude Code)
```

## 9. Генерация изображений: ComfyUI под управлением llama-swap

RTX 3090 (24 ГиБ) — VRAM-стена: LLM держит 21,6–22,8 ГиБ, генерация
Flux.1-schnell — до ~20 ГиБ. С 2026-12-29 контейнер ComfyUI управляется самим
llama-swap: модель `comfyui` в
`~/projects/llama.cpp-launcher/config/llama-swap.yaml`, эндпоинт
`/upstream/comfyui/`. Из docker-compose сервис убран. Ручные выгрузки и `/free`
больше не нужны. Запрос генерации автоматически выгружает LLM и поднимает
ComfyUI (в swap по умолчанию одна модель за раз). После простоя `globalTTL`
(300 с) ComfyUI выгружается, а LLM возвращается первым же запросом чата.

Почему не `comfyui_auto` и не `/comfyui/`: тот эндпоинт принудительно включает
`ignoreWebsockets`, а websocket не может запустить модель (409). Клиент OWUI
(`utils/images/comfyui.py`) сначала открывает WS `/ws?clientId=...`, потом
шлёт `POST /prompt` — на холодном старте генерация всегда ломалась бы. Здесь WS
— обычный запрос планировщика: он стартует модель, удерживает её на время
рендера, после закрытия WS идёт откат по TTL. Побочное ограничение: открытая
вкладка браузерного интерфейса ComfyUI через `/upstream/` закрепит модель
(постоянный WS) — браузерным UI не пользуйся.

Цепочка: OWUI → llm-relay (`host.docker.internal:9931`, поддерживает WS-upgrade)
→ llama-swap → контейнер `web-ai-chat-comfyui`.

### Образ, веса, workflow, обновление

- Образ: `web-ai-chat-comfyui:1.0` — локальная сборка из `./apps/comfyui`
  (ComfyUI v0.50.0 + custom_nodes ComfyUI-GGUF; не-root uid 1000). Текущий ID:
  `sha256:fd78b477709fee9bcd5b95027c64d71599b9b2de056bd9cc8bdcf73dcd27e05e`.
  Пересборка: `docker build -t web-ai-chat-comfyui:1.0 apps/comfyui` — больше
  ничего не нужно: контейнер поднимает swap, следующий запрос стартует уже на
  новом образе.
- Веса: `data/comfyui/models/` (~18,2 ГБ: `flux1-schnell-Q8_0.gguf`,
  `t5xxl_fp8_e4m3fn.safetensors`, `clip_l.safetensors`, `ae.safetensors`) —
  в образ не запечены и в бэкап не входят (скачиваются заново; контрольные
  размеры — PLAN.md, этап 31).
- Workflow: источник — `apps/comfyui/workflows/flux-schnell-txt2img.json`
  (UnetLoaderGGUF → DualCLIPLoader (flux) → VAELoader → KSampler: 4 шага,
  cfg 1.0, euler/simple, 1024×1024). Рабочая копия, которую шлёт OWUI, — в БД:
  `images.connections[].config.workflow`. При правке файла перенеси изменения в
  подключение (админка → Настройки → Изображения либо
  `POST /api/v1/images/config/update`).
- Порты: OWUI и swap ходят в контейнер по loopback. НАХОДКА (2026-12-29):
  `cmd` в конфиге swap использует `-p ${PORT}:8188` без адреса — docker биндит
  0.0.0.0, и пока контейнер жив (генерация + TTL 300 с) порт доступен из LAN,
  хотя у ComfyUI нет аутентификации. Исправление — `-p 127.0.0.1:${PORT}:8188`
  в `~/projects/llama.cpp-launcher/config/llama-swap.yaml` (и у `whisper`).

### Предупреждения в логах ComfyUI — безвредны (разобрано 2026-12-29)

- `[DEPRECATION WARNING] POST /prompt (GET /history, GET /view) was called without the /api prefix` — ComfyUI v0.50.0 объявил устаревшими маршруты без префикса `/api`; клиент OWUI 0.14.3 (`utils/images/comfyui.py`) ходит без префикса — так же в upstream master (проверено 2026-12-29), то есть обновлением OWUI пока не лечится. Маршруты без префикса продолжают работать; предупреждение логируется один раз на маршрут за запуск процесса. Менять url подключения (добавлять `/api`) НЕЛЬЗЯ: сломаются WS `/ws?clientId=...` (остаётся без префикса) и загрузка изображений (`{base_url}/api/upload/image` → `/api/api/...`). Реальный фикс — за префиксом `/api` в коде OWUI; после обновления образа проверь, исчезли ли предупреждения.
- `clip missing: ['text_projection.weight']` — при загрузке clip_l через DualCLIPLoader (workflow Flux) `comfy/sd.py` предупреждает об отсутствии ключа в `clip_l.safetensors`; для Flux он не нужен, генерация корректна (проверено тестом: PNG 512×512, HTTP 200).

### Проверка и тест

```bash
curl -s http://127.0.0.1:9931/running          # состояние comfyui: ready/ttl, порт
curl -s -X POST http://127.0.0.1:9931/api/models/unload/comfyui   # выгрузить вручную
docker ps --filter name=web-ai-chat-comfyui    # контейнер живёт только во время генерации + TTL
# тест генерации (админский ключ OWUI из .env): POST http://127.0.0.1:3000/api/v1/images/generations
#   {"model": "comfyui:flux1-schnell-Q8_0.gguf", "prompt": "..."}  → холодный старт ~30–60 с, генерация ~15 с
```

После правок конфига swap:
`cd ~/projects/llama.cpp-launcher && bin/llama-swap -config config/llama-swap.yaml -validate`,
затем `sudo systemctl restart llama-swap`. Если контейнер остался с VRAM после
ручного вмешательства (запущен мимо swap) —
`docker stop web-ai-chat-comfyui`.

### Замеры (2026-12-29, схема на docker compose — историческая справка)

| Шаг | Результат |
|---|---|
| Выгрузка `swift-qwen4-35b-a3b-q8-k-xl` | 200; `/running` пуст; VRAM 22287 → 298 МиБ |
| Генерация при выгруженной LLM (1024×1024, 4 шага) | 15 с; пик VRAM 20158 МиБ — только процесс ComfyUI, llama-server отсутствует |
| Перезагрузка после `/free` и фактического освобождения | 200; модель `ready` |
| Перезагрузка без ожидания освобождения | 500 `upstream command exited prematurely`; самостоятельное восстановление по завершении освобождения |

Примечание: у LLM в конфиге swap задан `--cache-ram 65536` — модель может занять
много системной RAM. 2026-12-29 генерация при загруженной LLM (UNet выгружался
в RAM) привела к исчерпанию RAM хоста: ComfyUI убит OOM-killer'ом (exit 137).
В новой схеме LLM выгружается swap'ом до старта ComfyUI, так что этот путь
закрыт.

## 10. Транскрибация речи: whisper под управлением llama-swap

С 2026-12-29 (этап 35 PLAN.md) транскрибация вынесена из встроенного
faster-whisper контейнера OWUI (CPU, модель `small`) в GPU-контейнер
`web-ai-chat-whisper` (faster-whisper 1.2.1, large-v3-turbo fp16) под
управлением llama-swap (модель `whisper` в
`~/projects/llama.cpp-launcher/config/llama-swap.yaml`). Движок OWUI — `openai`
(таблица `config`: `audio.stt.engine=openai`,
`audio.stt.openai.api_base_url=http://host.docker.internal:9931/upstream/whisper/v1`,
`audio.stt.model=large-v3-turbo`; ключ-заглушка `whisper-placeholder`).

VRAM-стена та же, что у ComfyUI (раздел 9): один GPU-потребитель за раз. Swap
выгружает чат-LLM на время транскрибации и возвращает её после простоя
`globalTTL` (300 с) whisper. Холодный старт whisper — загрузка модели на GPU
(~10–20 с). `/health` отвечает 200 только после готовности: checkEndpoint swap'а
ждёт её.

Модель предзагружена: `data/whisper/models/large-v3-turbo` (репозиторий
`deepdml/faster-whisper-large-v3-turbo-ct2`, ~1,6 ГБ; у Systran готового
ct2-репозитория turbo нет) — в рантайме ничего не скачивается. Язык: русский
форсируется сервером (`WHISPER_LANGUAGE=ru` — дефолт образа; применяется, когда
запрос не несёт language). Для длинных записей: пакетный вывод
(`BatchedInferencePipeline`, `WHISPER_BATCH_SIZE=8`) и VAD-фильтр
(`WHISPER_VAD_FILTER=true`). Таймаут цепочки: OWUI
`AIOHTTP_CLIENT_TIMEOUT=3600` (docker-compose.yml, этап 35), релей — 3600 с;
час аудио транскрибируется за 4–5 минут (замеренный RTF ~0,07 против ~0,33 у
локального `small` на CPU).

Образ: `docker build -t web-ai-chat-whisper:1.0 -f apps/whisper/Dockerfile .`
(контекст — корень репозитория, как у docgen/tts — C2/D3; конвенции как у
tts/docgen/comfyui: uid 1000, cap_drop ALL, no-new-privileges, cpuset узла 0);
снимок зависимостей — `apps/whisper/requirements.lock.txt` (av и ctranslate2
закреплены по версиям живого контейнера OWUI: av 19.x ломает faster-whisper
1.2.1).

### Проверка и тест

```bash
curl -s http://127.0.0.1:9931/running                            # whisper: ready/ttl, порт
docker ps --filter name=web-ai-chat-whisper                      # контейнер живёт во время транскрибации + TTL
curl -s -X POST http://127.0.0.1:9931/upstream/whisper/v1/audio/transcriptions \
     -F file=@audio.mp3                                          # прямой тест (модель стартует запросом)
# через OWUI (админский ключ из .env): POST http://127.0.0.1:3000/api/v1/audio/transcriptions -F file=@audio.mp3
curl -s -X POST http://127.0.0.1:9931/api/models/unload/whisper  # выгрузить вручную
```

После правок конфига swap:
`cd ~/projects/llama.cpp-launcher && bin/llama-swap -config config/llama-swap.yaml -validate`,
затем `sudo systemctl restart llama-swap`.