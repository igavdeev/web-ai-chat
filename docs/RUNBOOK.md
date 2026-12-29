# RUNBOOK: Open WebUI + локальная модель

Рабочий каталог: `~/projects/web-ai-chat`. Фактическая сборка описана в `docs/ARCHITECTURE.md`,
история решений и этапов — в `docs/PLAN.md`.

## 1. Запуск и остановка

Запуск ручной (`restart: no` у всех сервисов — после перезагрузки хоста стек сам не поднимется).
Исключение — llama-swap: системный юнит `/etc/systemd/system/llama-swap.service`
включён в автозапуск (`systemctl start|stop|restart|status llama-swap`,
логи — `journalctl -u llama-swap`).

```bash
cd ~/projects/web-ai-chat
docker compose up -d              # запуск; open-webui ждёт healthy у postgres/valkey/searxng/docling/tts (~20–60 с, docling — до ~90 с)
docker compose ps                 # healthcheck-статусы всех 8 сервисов
docker compose logs -f open-webui # логи веб-части
docker compose down               # остановка (данные в ./data сохраняются)
```

Полный цикл `down` → `up` историю не теряет (проверено этапом 5).

Зависимость от llama-swap (с 2026-12-24, `docs/PLAN-llama-swap.md`): чат отвечает только
пока активен `llama-swap.service` и слушает `127.0.0.1:9931`. Модели не прогреваются
заранее (хук preload отключён в `~/projects/llama.cpp-launcher/config/llama-swap.yaml`) —
стартуют по первому запросу, он будет медленным (холодный старт модели). Стек от его
отсутствия не падает, но запросы к модели вернут ошибку. cc-proxy и GPU-монитор (нужны
для Claude Code) в стек не входят — их поднимает на хосте `llama-router.sh proxy start`
(`~/projects/llama.cpp-launcher`).
`llm-relay` (nginx в host-сети) поднимается вместе со стеком — он входит в compose.

Конфигурация моделей — `~/projects/llama.cpp-launcher/config/llama-swap.yaml` (вне проекта;
бинарник — `~/projects/llama.cpp-launcher/bin/llama-swap`). После правки конфига: проверить
`bin/llama-swap -config config/llama-swap.yaml -validate` из каталога
`~/projects/llama.cpp-launcher`, затем применить `sudo systemctl restart llama-swap`
и убедиться в `journalctl -u llama-swap`.

ВНИМАНИЕ: llama-роутер (`llama-router.sh start`) и llama-swap используют одну видеокарту
и порт `127.0.0.1:9931` — одновременно их запускать нельзя. Миграция завершена 2026-12-24,
роутер выведен из работы; запуск роутера — это откат (см. `docs/PLAN-llama-swap.md`,
«Механизм отката»).

## 2. Доступ

- Браузер: `https://192.168.10.10` (Caddy на хосте → `127.0.0.1:3000` → контейнер).
  Сертификат самоподписанный (`/etc/caddy/dell-desktop.pem` + `dell-desktop.key`,
  действует до 29.12.2027) —
  браузер покажет предупреждение, пока корень не добавлен в доверенные.
- Прямой локальный адрес: `http://127.0.0.1:3000` (только с хоста, привязка к loopback).
- Админ-API для скриптов: заголовок `Authorization: Bearer $OWUI_API_KEY` (значение в `.env`).
  Пример: `curl -sk -H "Authorization: Bearer $(grep ^OWUI_API_KEY .env | cut -d= -f2)" https://192.168.10.10/api/v1/chats/`

## 3. Песочница docgen (генерация документов)

- Сборка и обновление образа:

```bash
cd ~/projects/web-ai-chat
docker compose build docgen && docker compose up -d docgen
```

  Образ `web-ai-chat-docgen:1.0` собирается из `./apps/docgen`; зависимости
  закреплены в `requirements.lock.txt`, интернет на этапе выполнения не нужен.
  Текущий закреплённый ID образа: `sha256:c46791855abe7578fccf1f127452dfdb08a42a9e046df4a958a2a2ec9cf1f3e9`
  (пересборка 2026-12-29, этап 34).

- Правка существующих документов (этап 34, 2026-12-29): инструменты `edit_docx`,
  `edit_xlsx`, `edit_pptx`, `edit_pdf`, `edit_txt`. Вход — существующий файл
  параметром (base64, лимит 10 МБ) либо путь в `/gen` (bind `data/gen` на хосте);
  результат сохраняется рядом как `<имя>-edited.<расширение>` и отдаётся по
  подписанной ссылке. Ограничения `edit_pdf` (pypdf): содержательная правка
  текста недоступна — доступны метаданные, поворот/извлечение страниц и
  текстовый overlay; слияние PDF не реализовано.

- Ссылки на скачивание живут 24 ч (`exp` в URL). После смены `DOCGEN_SIGNING_KEY`
  в `.env` старые ссылки становятся недействительны (403); файл нужно
  перегенерировать повторным вызовом инструмента в чате.

- Чистка `data/gen`: автоматическая — раз в час удаляются файлы старше 24 ч.
  Вручную: `rm data/gen/<файл>` либо `find data/gen -type f -mmin +1440 -delete`.
  В каталоге только результаты генерации, пользовательские файлы сюда не ложатся.

- Регистрация MCP-сервера живёт в БД (таблица `config`, ключ `tool_server.connections`)
  и восстанавливается из pg_dump — повторная регистрация не нужна.

- Живость: `curl -s http://127.0.0.1:8090/health`.

## 4. Синтез речи (tts)

- Сборка и обновление образа:

```bash
cd ~/projects/web-ai-chat
docker compose build tts && docker compose up -d tts
```

  Образ `web-ai-chat-tts:1.0` собирается из `./apps/tts`; зависимости закреплены
  в `requirements.lock.txt` (`piper-tts==1.9.2`). Модель голоса `data/tts/`
  (~61 МБ, `ru_RU-dmitri-medium`) скачана заранее и монтируется только для
  чтения; при потере — заново с HuggingFace (каталог `rhasspy/piper-voices`),
  контрольные суммы зафиксированы в `docs/PLAN.md` (этап 24).

- Живость: порты наружу не публикуются, поэтому проверка изнутри контейнера:

```bash
docker compose exec -T tts python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read().decode())"
```

  Внешняя проверка сквозным запросом: кнопка «динамик» под сообщением в чате
  (OWUI → `POST /api/v1/audio/speech` → сервис `tts`).

- Настройки озвучивания живут в БД (таблица `config`): `audio.tts.engine=openai`,
  `audio.tts.openai.api_base_url=http://tts:8000/v1`,
  `audio.tts.model=audio.tts.voice=ru_RU-dmitri-medium`. Смена значений —
  админка → Настройки → Аудио; ключ API — заглушка, сервис его не проверяет.

- Лимиты: длина входного текста ограничена `TTS_MAX_INPUT_CHARS` (по умолчанию
  20000 знаков; при превышении — 400). Конкурентность — одна генерация за раз
  (один воркер uvicorn + блокировка); параллельные запросы сериализуются, не падают.

- Чистка кэша озвучивания: OWUI кладёт mp3 в `data/openwebui/cache/audio/speech/`
  (`<sha256>.mp3` + `.json`) и сам его не чистит. Вручную:

```bash
docker compose exec -T open-webui sh -c 'rm -rf /app/backend/data/cache/audio/speech && mkdir -p /app/backend/data/cache/audio/speech'
```

  **Важно:** каталог обязательно пересоздавать после удаления — он создаётся
  только при старте контейнера OWUI (`SPEECH_CACHE_DIR.mkdir` на уровне модуля,
  `routers/audio/__init__.py:79`). Если удалить каталог на живом контейнере,
  озвучивание сломается до перезапуска с ошибкой ffmpeg `Error opening output
  ...: No such file or directory` (регрессия обнаружена 2026-12-22 при живой
  проверке UI после приёмки этапа 28). Файлы принадлежат root (создал контейнер
  OWUI) — удаление только через контейнер, с хоста без sudo не получится. Кэш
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
`/etc/systemd/system/llama-swap.service`); в снимок ниже они включаются отдельной строкой.

Каталоги `data/gen/` (сгенерированные документы) и `data/tts/` (модель голоса,
~61 МБ) в копию не включаются: `data/gen` — временные файлы (живут 24 ч,
автоочистка, раздел 3), `data/tts` скачивается заново с HuggingFace
(раздел 4).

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

Бинарник `~/projects/llama.cpp-launcher/bin/llama-swap` в копию не входит (вне каталога
проекта) — на новом хосте брать из архива релиза (см. `docs/PLAN-llama-swap.md`, этап 1).

Если `tar` падает с «Отказано в доступе» на файлах внутри `data/openwebui/cache/` —
часть кэша HF-моделей скачал контейнер от root (права 600, хосту не читается).
Проверка: `find data/openwebui ! -readable -type f`. Обход без sudo — выдать права
через контейнер OWUI (он работает от root):

```bash
docker compose exec -T open-webui chmod a+r /app/backend/data/cache/<путь-из-вывода-find>
```

Проверка бэкапа (выполнена 2026-12-21, этап 9): дамп развёрнут в отдельную базу
`openwebui_restore_test`, число строк `chat`/`chat_message`/`user`/`config` совпало с рабочей
(2/4/1/433), содержимое сообщений (включая ответ этапа 7, ~53 КБ) восстановлено без потерь.
Тестовая база удалена. Рекомендуемая периодичность: pg_dump — ежедневно (дамп сжатый ~1 МБ),
`data/openwebui` — при изменении загруженных файлов.

## 6. Восстановление

1. Поднять postgres: `docker compose up -d postgres` (остальное не нужно до проверки БД).
2. Создать базу и залить дамп:

```bash
docker compose exec -T postgres psql -U webui -d postgres \
  -c "CREATE DATABASE openwebui OWNER webui;"
gunzip -c backups/<дата>/openwebui.sql.gz \
  | docker compose exec -T postgres psql -U webui -d openwebui -v ON_ERROR_STOP=1
```

3. Вернуть каталоги: `data/openwebui` (распаковать `openwebui-data.tar.gz` в `data/`),
   `.env`, `config/searxng/`.
4. `docker compose up -d` — стек поднимется на восстановленных данных.
5. llama-swap: положить бинарник `~/projects/llama.cpp-launcher/bin/llama-swap` (из архива
   релиза, в бэкапе его нет), восстановить конфиг `~/projects/llama.cpp-launcher/config/llama-swap.yaml`
   и юнит `/etc/systemd/system/llama-swap.service` (из снимка, раздел 5), затем
   `sudo systemctl enable --now llama-swap` (перед этим убедиться, что llama-роутер
   остановлен — общий порт 9931). Проверка: `curl -s http://127.0.0.1:9931/health` → `OK`.
6. Строки-переопределения моделей OWUI (нужны, если БД создана заново или дамп их не
   содержит — дамп 2026-12-24 их содержит): пересоздать `qwen4-35b-a3b-ud-iq4-xs` и
   `qwen3-vl-8b` телами из `config/owui/models-overrides.json`
   (`POST /api/v1/models/create` с ключом администратора `OWUI_API_KEY`; поле `params`
   обязательно — без него 422), затем обновить кэш моделей `GET /api/models?refresh=true`.
   Без этих строк чат не позовёт VLM для видео и пропустит RAG-инъекцию файлов для
   `qwen4-35b-a3b-ud-iq4-xs` (ARCHITECTURE §12).

Valkey (`data/redis`) в восстановлении не участвует: это кэш и WebSocket-шина,
при потере содержимого просто пересоздаётся.

## 7. Troubleshooting

| Симптом | Действие |
|---|---|
| `docker compose ps` — контейнер не healthy | `docker compose logs <сервис>`; у postgres/valkey/searxng есть healthcheck, у open-webui `start_period: 60s` — подождать минуту после чистого старта |
| Чат отвечает ошибкой подключения к модели | Проверить swap: `systemctl status llama-swap`, `curl -s http://127.0.0.1:9931/health`, `curl -s http://127.0.0.1:9931/v1/models`; затем relay: `docker compose exec open-webui python3 -c "import urllib.request; print(urllib.request.urlopen('http://host.docker.internal:9931/v1/models').read()[:200])"` |
| В чате нет инструментов поиска/анализа | В БД должно быть `web.search.enable=true` (админка → Настройки → Веб-поиск); модель должна поддерживать tool calling |
| Модель в чате сменилась не на ту / долгий первый ответ | Смена модели в выпадающем списке = llama-swap: выгрузка текущей + загрузка новой (5–84 с в зависимости от модели — замеры в `docs/PLAN-llama-swap.md`, этап 3; кэш промптов сбрасывается). Вернуть активную модель вручную; сервис общий с CLI-сессиями (cc-proxy) — переключение в чате влияет и на них |
| Загрузка аудио/видео не транскрибируется | Конвейер включён (этап 12): в БД `audio.stt.supported_content_types = ["audio/*", "video/*"]`, whisper-модель `small` лежит в `data/openwebui/cache/whisper/models`. Если не транскрибируется — проверить эти значения в таблице `config` и наличие каталога модели. Учтите: для mp4 при `video_input=true` приоритет у кадрового пути (модель видит кадры), транскрипт внедряется для mkv/mp3 и других нетипичных для vision контейнеров |
| Ошибка вида «HF_HUB_OFFLINE» / модель не скачана | Контейнер работает в `OFFLINE_MODE=true` и в интернет не выйдет: файлы нужно положить в `data/openwebui/cache/` на хосте заранее |
| docling не healthy / документы не читаются | Первый старт до ~90 с; `docker compose logs docling`. В БД должно быть `rag.content_extraction_engine=docling`. Текст (.txt/.log и т.п.) читает встроенный загрузчик OWUI, не Docling |
| Генерация документов не срабатывает | Проверить живость: `curl -s http://127.0.0.1:8090/health`; `docker compose logs docgen`; регистрация MCP-сервера в БД: `docker compose exec postgres psql -U webui -d openwebui -c "SELECT value FROM config WHERE key='tool_server.connections';"` |
| Ссылка `/gen/...` отдаёт 403 | Ссылка просрочена (24 ч) или изменён `DOCGEN_SIGNING_KEY` — перегенерировать файл вызовом инструмента в чате (раздел 3) |
| Озвучивание не работает (нет mp3, ошибка воспроизведения) | Проверить `audio.tts.engine=openai` и `audio.tts.openai.api_base_url=http://tts:8000/v1` в таблице `config`; живость tts — раздел 4; `docker compose logs tts open-webui`. Если в логах ffmpeg `Error opening output ... No such file or directory` — удалён каталог кэша речи, пересоздать `mkdir -p` (раздел 4) |
| Транскрипт не на русском / язык определён неверно | В окружении open-webui должен быть `WHISPER_LANGUAGE=ru` (читается при импорте — правка env требует `docker compose up -d --force-recreate open-webui`); проверить: `docker compose exec open-webui printenv WHISPER_LANGUAGE` |
| Caddy не проксирует | На хосте: `systemctl status caddy`, конфиг `/etc/caddy/Caddyfile`, лог `/var/log/caddy/chat.log` |
| Нужно сбросить пароль администратора | Через БД: `UPDATE "user" SET role='admin' WHERE email='…'` либо пересоздать первого пользователя при `ENABLE_SIGNUP=true` (временно, потом вернуть `false`) |
| Модель не стартует после смены варианта сборки llama.cpp | Пути к `llama-server` в `cmd` конфига swap абсолютные и не следуют за `build-variants.conf`: после `update-llama.cpp.sh --use` проверить `/home/igavdeev/projects/llama.cpp/build/bin/llama-server --version`; при расхождении — поправить `cmd` в `~/projects/llama.cpp-launcher/config/llama-swap.yaml`, прогнать `-validate` и `sudo systemctl restart llama-swap` |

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
~/projects/llama.cpp-launcher/llama-router.sh proxy status        # cc-proxy + GPU-монитор (для Claude Code)
```