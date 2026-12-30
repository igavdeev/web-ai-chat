# Архитектура: Open WebUI + локальная модель

Дата фиксации: 2026-12-22 (по результатам этапов 1–28 из PLAN.md).
Обновлено 2026-12-24: переход на llama-swap (docs/PLAN-llama-swap.md).
Обновлено 2026-12-29: генерация изображений ComfyUI (этапы 30–33, раздел 16),
правка документов docgen (этап 34), GPU-транскрибация whisper (этап 35).
Рабочий каталог проекта: `~/projects/web-ai-chat`.

## 1. Назначение

Open WebUI — веб-чат с историей, веб-поиском (SearXNG) и анализом веб-страниц.
Он работает на локальных моделях через `llama-swap` с горячей подменой, на том
же ПК. Чтение документов (.docx, .xlsx, .pptx, .pdf) идёт через конвертер
Docling. Генерация документов (.docx, .xlsx, .pptx, .pdf, .txt) идёт в
изолированной песочнице `docgen` по MCP. Генерация изображений — Flux.1-schnell
в контейнере ComfyUI под управлением llama-swap (раздел 16). Аудио:
транскрибация речи — GPU-контейнер whisper large-v3-turbo под управлением
llama-swap; синтез речи — сервис `tts` на Piper (раздел 15). Доступ —
`https://192.168.10.10` через Caddy на хосте.

## 2. Схема

```mermaid
flowchart TD
    browser["Браузер"] -->|"https://192.168.10.10:443 — самоподписанный сертификат, CN/SAN = IP"| caddy["Caddy (хост, systemd; /etc/caddy/Caddyfile)"]
    caddy -->|"handle /gen/* → reverse_proxy 127.0.0.1:8090 (скачивание файлов)"| docgen
    caddy -->|"handle /ui/* → reverse_proxy 127.0.0.1:9931 (добавлен 2026-12-29)"| swap
    caddy -->|"иначе reverse_proxy 127.0.0.1:3000, flush_interval -1 (SSE), request_body 2GB, лог /var/log/caddy/chat.log"| owui["open-webui (контейнер; 127.0.0.1:3000 → 8080; единственная опубликованная точка)"]
    subgraph ai["Сеть ai (bridge)"]
        pg["postgres (pgvector/pgvector:1.0.0-pg19) — история чатов, настройки, RAG-векторы"]
        vk["valkey (valkey/valkey:9-alpine) — кэш, WebSocket (pub/sub, канал socketio)"]
        sx["searxng (searxng/searxng:2026.12.26-34c191342) — веб-поиск, без внешних API-ключей"]
        dl["docling (docling-serve v1.43.0; 5001 только внутри сети ai) — конвертация docx/xlsx/pptx/pdf → markdown"]
        docgen["docgen (локальная сборка, корневой контекст; 127.0.0.1:8090 + сеть ai)<br>MCP-сервер /mcp: генерация docx/xlsx/pptx/pdf/txt; файлы в ./data/gen"]
        tts["tts (локальная сборка, корневой контекст; порты не публикуются, только сеть ai)<br>Piper ru_RU-dmitri-medium: POST /v1/audio/speech (OpenAI-совместимый API)"]
    end
    owui -->|"история, настройки, RAG"| pg
    owui -->|"WEBSOCKET_MANAGER=redis, db 1"| vk
    owui -->|"http://searxng:8080/search"| sx
    owui -->|"DoclingLoader, http://docling:5001"| dl
    owui -->|"MCP http://docgen:8090/mcp"| docgen
    owui -->|"http://tts:8000"| tts
    owui -->|"OpenAI API и /upstream/comfyui/, /upstream/whisper/ — http://host.docker.internal:9931"| relay["llm-relay (nginx, host-сеть) — слушает 172.17.0.1:9931 (адрес docker0), подменяет Host, пробрасывает WS-upgrade"]
    relay -->|"127.0.0.1:9931"| swap["llama-swap на хосте (127.0.0.1:9931, NUMA-узел 0, RTX 3090) — один GPU-потребитель в VRAM одновременно, горячая подмена по запросу"]
    swap --> gguf["GGUF-модели (~/projects/llama.cpp-launcher/config/llama-swap.yaml, 10 моделей)"]
    swap -->|"docker run по запросу, unlisted"| comfy["comfyui (web-ai-chat-comfyui:1.0) — Flux.1-schnell txt2img, генерация изображений, раздел 16"]
    swap -->|"docker run по запросу, unlisted"| whisper["whisper (web-ai-chat-whisper:1.0) — faster-whisper large-v3-turbo, транскрибация, раздел 15"]
```

Стек-проект не имеет преемственности с прежним: он написан с нуля. Каталог
прежнего проекта `web-ai-chat.old` удалён после переустановки ОС 2026-12.

## 3. Компоненты

| Сервис | Образ | Сеть | Порты | Роль |
|---|---|---|---|---|
| postgres | `pgvector/pgvector:1.0.0-pg19` | bridge `ai` | 5432 (внутренний) | история чатов, RAG, конфиг OWUI |
| valkey | `valkey/valkey:9-alpine` | bridge `ai` | 6379 (внутренний) | кэш, WebSocket-шина (`WEBSOCKET_MANAGER=redis`, db 1) |
| searxng | `searxng/searxng:2026.12.26-34c191342` (закреплён тегом релиза) | bridge `ai` | 8080 (внутренний) | веб-поиск (`http://searxng:8080/search?q=<query>&format=json`) |
| llm-relay | сборка `./apps/relay` (nginx:alpine) | host | 172.17.0.1:9931 | ретрансляция к llama-swap с подменой Host |
| docling | `ghcr.io/docling-project/docling-serve:${DOCLING_VERSION:-v1.43.0}` (закреплён релизным тегом) | bridge `ai` | 5001 (внутренний) | конвертация docx/xlsx/pptx/pdf → markdown (раздел 13) |
| docgen | локальная сборка из корневого контекста (`web-ai-chat-docgen:1.0`, dockerfile `apps/docgen/Dockerfile`) | bridge `ai` | 127.0.0.1:8090→8090 | песочница генерации документов по MCP (раздел 14) |
| tts | локальная сборка из корневого контекста (`web-ai-chat-tts:1.0`, закреплён ID образа, dockerfile `apps/tts/Dockerfile`) | bridge `ai` | не публикуется | синтез речи, Piper `ru_RU-dmitri-medium` (раздел 15) |
| open-webui | `ghcr.io/open-webui/open-webui:${OWUI_VERSION:-0.14.3}` (закреплён релизным тегом, см. раздел 12) | bridge `ai` | 127.0.0.1:3000→8080 | веб-интерфейс, API, оркестрация |

У всех контейнеров: `restart: unless-stopped` (автозапуск при загрузке хоста,
кроме вручную остановленных), `cpuset: "8-15,24-31"` (NUMA-узел 1 — не
конкурирует с GPU и моделью на узле 0), healthcheck и лог-ротация json-file
20м×5. Расширение cpuset до 0-31 (2026-12-23: open-webui и docling — под
CPU-транскрибацию whisper и крупные PDF) отменено 2026-12-29: транскрибация
вынесена в GPU-контейнер whisper (этап 35), общий cpuset — узел 1.

Локальные образы docgen/tts/whisper собираются из корневого контекста
репозитория (`dockerfile apps/<сервис>/Dockerfile`, исключения — корневой
`.dockerignore`). Они используют общий каркас запуска и health
`apps/common/servicekit.py` (план улучшений C2/D3): типизированное состояние
`ServiceState`. Есть деградация в 503 при ошибке загрузки модели — у tts
отсутствующая модель больше не роняет старт RuntimeError'ом. `open-webui`
стартует только после healthy у postgres, valkey, searxng, docling и tts
(`depends_on`). У searxng урезаны привилегии (`cap_drop: [ALL]`, добавлены
только CHOWN/SETGID/SETUID).

GPU-контейнеры `comfyui` и `whisper` в compose не входят. Их жизненным циклом
управляет llama-swap (`docker run` по запросу, `cpuset-cpus 0-7,16-23` — узел 0,
`unlisted: true`); разделы 7 и 16.

## 4. Сетевые пути (важные детали)

- **Браузер → OWUI**: Caddy на хосте, 443 → `127.0.0.1:3000` → контейнер 8080.
  `flush_interval -1` обязателен для SSE-стриминга ответов чата. Read-таймауты
  обнулены — под долгие генерации. `request_body max_size 2GB` — под загрузку
  файлов в чат.
- **OWUI → модель**: подключение OpenAI `http://host.docker.internal:9931/v1`.
  Прямой доступ контейнера к llama-swap невозможен: swap слушает только
  loopback `127.0.0.1:9931`. Поэтому добавлен `llm-relay`: nginx в host-сети
  слушает `172.17.0.1:9931` — именно в этот адрес внутри контейнеров
  резолвится `host.docker.internal` (через `extra_hosts: host-gateway`) — и
  пересылает запросы на `127.0.0.1:9931`. В LAN наружу он не торчит: `172.17.0.1`
  доступен только с хоста и из контейнеров. CORS у моделей swap задан на
  `https://192.168.10.10` — это не мешает: OWUI ходит в API серверной
  стороной, из браузера запросов на 9931 нет.
- **WebSocket**: socket.io смонтирован в `/ws` (main.py:793), то есть
  `wss://192.168.10.10/ws/socket.io/?EIO=4&transport=websocket`; через
  Valkey-менеджер (pub/sub, канал `socketio`). Проверено через Caddy:
  polling-хендшейк, апгрейд до WebSocket (101) и accept соединения
  (`40{"sid":...}`).
- **OWUI → Docling**: при `rag.content_extraction_engine=docling`
  docx/xlsx/pptx/pdf конвертируются через `http://docling:5001`
  (`/v1/convert/file/async`, DoclingLoader). Текст (.txt/.log и т.п.) читает
  встроенный загрузчик OWUI. Наружу docling не опубликован — только сеть `ai`.
- **OWUI → docgen**: MCP-сервер инструментов зарегистрирован в БД
  (`tool_server.connections`, URL `http://docgen:8090/mcp`). Модель вызывает
  генерацию документов из контейнера open-webui по сети `ai`.
- **Браузер → docgen (скачивание)**: Caddy `handle /gen/*` → `127.0.0.1:8090`.
  Ссылки подписаны (`?exp=…&token=…`, HMAC-SHA256, TTL 24 ч). При любой
  ошибке — 403.
- **OWUI → tts**: `audio.tts.openai.api_base_url=http://tts:8000/v1` — запросы
  синтеза уходят из контейнера open-webui по сети `ai` на `http://tts:8000`
  (`/audio/speech`, списки — `/audio/models`, `/audio/voices`). Заголовок
  `Authorization: Bearer <ключ-заглушка>` обязателен, сам сервис ключ не
  проверяет. Наружу tts не опубликован. Браузер с сервисом не общается:
  озвучивание идёт через `POST /api/v1/audio/speech` самого OWUI (раздел 15).
- **OWUI → comfyui/whisper**: через тот же релей и llama-swap —
  `http://host.docker.internal:9931/upstream/comfyui/` (генерация изображений,
  раздел 16) и `.../upstream/whisper/v1` (транскрибация, раздел 15). Релей
  пробрасывает WS-upgrade: клиент ComfyUI в OWUI сначала открывает WS
  `/ws?clientId=...` — без этого холодный старт модели ломался бы. Браузер
  напрямую с этими контейнерами не общается.

## 5. Данные (тома в `./data`)

| Каталог | Внутри контейнера | Содержимое | Размер (2026-12-21) |
|---|---|---|---|
| `data/postgres/19/docker` | PGDATA `/var/lib/postgresql/19/docker` | БД `openwebui`: чаты, пользователи, настройки, векторы | ~72 МБ |
| `data/openwebui` | `/app/backend/data` | `cache/` — офлайн-модель эмбеддингов `all-MiniLM-L6-v2` (~889 МБ), кэш транскрипций и mp3-кэш озвучивания `cache/audio/speech` (раздел 15); `uploads/` — загруженные файлы | ~889 МБ |
| `data/redis` | `/data` | AOF + RDB Valkey (кэш, WebSocket-события) | ~2 МБ |
| `data/gen` | `/gen` (docgen) | сгенерированные документы; автоочистка — файлы старше 24 ч | ~0,4 МБ |
| `data/tts` | `/models:ro` (tts) | голосовая модель Piper `ru_RU-dmitri-medium.onnx` + `.onnx.json` (61 МБ); в образ не запекается, скачивается заранее | ~61 МБ |
| `data/comfyui` | `/comfyui/{models,input,output,user}` (comfyui) | веса Flux.1-schnell (~18,2 ГБ: unet GGUF Q8, t5xxl fp8, clip_l, VAE); в образ не запекаются | ~18,2 ГБ |
| `data/whisper` | `/models` (whisper) | faster-whisper large-v3-turbo (~1,6 ГБ); в образ не запекается | ~1,6 ГБ |
| `config/searxng` | `/etc/searxng` | настройки SearXNG (в каталоге проекта, не том) | — |

ВНИМАНИЕ: при `OFFLINE_MODE=true` контейнер OWUI не выходит в интернет.
Поэтому каталог `data/openwebui/cache` (эмбеддинг-модель) — обязательная часть
резервной копии. Без него OWUI на новой машине не сможет считать эмбеддинги.

## 6. Конфигурация

- **`.env`** (chmod 600, в репозиторий не добавляется) — секреты
  (`POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `SEARXNG_SECRET`, `WEBUI_SECRET_KEY`,
  `OWUI_API_KEY`, `DOCGEN_SIGNING_KEY`) и значения по умолчанию для новой
  установки. Версии образов (`OWUI_VERSION`, `DOCLING_VERSION` и др.),
  `DOCGEN_PUBLIC_BASE_URL` и `TTS_MAX_INPUT_CHARS` переопределяются там же —
  шаблон в `.env.example`.
- **Настройки самого OWUI живут в БД** (таблица `config`, ~433 строки,
  ключ/value-json). Изменения через админку или API применяются сразу и
  переживают пересоздание контейнера. Переменные окружения только сеют значения
  по умолчанию при первом старте (config.py:1199–1255). Активные настройки
  веб-поиска — в БД, не в `.env`.
- Ключевые значения текущего стенда: `VECTOR_DB=pgvector`, `OFFLINE_MODE=true`,
  `ENABLE_SIGNUP=false`, `DEFAULT_USER_ROLE=pending`, `WEBSOCKET_MANAGER=redis`,
  `web.search.enable=true`, `web.search.engine=searxng`, `web.search.result_count=6`,
  подключение модели `http://host.docker.internal:9931/v1`; аудио (раздел 15):
  `audio.stt.engine=openai`, `audio.stt.openai.api_base_url=http://host.docker.internal:9931/upstream/whisper/v1`,
  `audio.stt.model=large-v3-turbo`, `audio.tts.engine=openai`,
  `audio.tts.openai.api_base_url=http://tts:8000/v1`,
  `audio.tts.model=audio.tts.voice=ru_RU-dmitri-medium`, `audio.tts.split_on=punctuation`;
  генерация изображений (раздел 16): `image_generation.enable=true`,
  `images.connections` — подключение `comfyui` (`http://host.docker.internal:9931/upstream/comfyui`,
  модель `flux1-schnell-Q8_0.gguf`, workflow в `config.workflow`). Env `WHISPER_LANGUAGE=ru`
  у open-webui с этапом 35 не действует (сохранён для отката на локальный whisper).
- Сертификат Caddy: `/etc/caddy/dell-desktop.pem` + `/etc/caddy/dell-desktop.key`
  (самоподписанный, действует до 29.12.2027).

## 7. Модели и llama-swap

- llama-swap v286 (`~/projects/llama.cpp-launcher/bin/llama-swap`, в git не
  входит) слушает `127.0.0.1:9931`; конфиг —
  `~/projects/llama.cpp-launcher/config/llama-swap.yaml` (вне проекта). Модель
  запускается как дочерний `llama-server` на выделенном порту (макросы
  `${PORT}`/`${MODEL_ID}`). Swap сам подменяет модель по запросу. Запуск —
  системный юнит `/etc/systemd/system/llama-swap.service` (включён, автозапуск
  при загрузке); логи — `journalctl -u llama-swap` (ручной запуск через nohup
  на время миграции не используется).
- Одна модель в VRAM одновременно (`matrix` не задан — по умолчанию так); смена
  модели = выгрузка текущей + загрузка новой со сбросом кэша промптов. Сервис
  **общий** с CLI-сессиями (cc-proxy → `127.0.0.1:9931`) — переключение в чате
  влияет и на них.
- Модели (2026-12-24, 10 записей): `qwen3.6-35b-a3b`, `qwen3.8-flash-next`,
  `swift-qwen3.8-flash-next`, `qwen4-35b-a3b-ud-iq4-xs`, `qwen4-35b-a3b-q4-k-xl`,
  `swift-qwen4-35b-a3b-iq4-xs`, `swift-qwen4-35b-a3b-iq4-xs-nl`,
  `swift-qwen4-35b-a3b-q8-k-xl`, `qwen3-coder-next`, `qwen3-vl-8b`
  (актуальный список — `GET /v1/models`). Имена сохранены как model id прежних
  пресетов `config.ini` — потребители не переименовывались.
- Кроме чат-моделей, в swap заведены две `unlisted` docker-run записи (не
  показываются в `/v1/models`): `comfyui` — генерация изображений (раздел 16),
  `whisper` — транскрибация (раздел 15). Та же VRAM-стена: swap выгружает LLM
  перед стартом GPU-контейнера и возвращает её после простоя `globalTTL`
  (300 с); `cmd`/`cmdStop` — `docker run`/`docker stop` контейнеров
  `web-ai-chat-comfyui` и `web-ai-chat-whisper`, `unloadTimeout: 30`,
  `cpuset-cpus 0-7,16-23` (узел 0).
- Глобально: `ttl = 300` с (выше `KEEP_WARM=240` у cc-proxy — прогрев
  классификатора приходит раньше истечения ttl, модель не выгружается между
  прогревами), `hooks.preload` отключён (2026-12-26): модели не прогреваются на
  старте swap, а стартуют по первому запросу — он будет медленным (холодный
  старт, 5–84 с по замерам этапа 3 `docs/PLAN-llama-swap.md`). Параметры команд
  — из пресетов `config.ini` (numactl, engram-шарды, `override-tensor`, MTP);
  окружение задано явно: `GGML_OP_OFFLOAD_MIN_BATCH=128` всем,
  `LLAMA_ARG_THINK_BUDGET_MESSAGE` — 5 моделям семейства qwen4.
- Эмбеддинги RAG — офлайн-модель внутри контейнера OWUI (CPU), НЕ через swap:
  иначе каждый RAG-запрос инициировал бы смену модели.
- Tool calling: моделям задан `--jinja`; поддержка вызова инструментов проверена
  живым тестом для `qwen4-35b-a3b-ud-iq4-xs` (этапы 6–7 PLAN.md).
- Риск: абсолютный путь к `llama-server` в `cmd` всех 10 моделей зашит в конфиг
  swap и не связан с `build-variants.conf` роутера — после смены варианта
  сборки (`update-llama.cpp.sh --use`) проверить
  `/home/igavdeev/projects/llama.cpp/build/bin/llama-server --version` и при
  расхождении поправить `cmd` в
  `~/projects/llama.cpp-launcher/config/llama-swap.yaml` (подробнее — RUNBOOK §7).

## 8. Чаты и история

- Хранение: таблицы `chat` и `chat_message` (сообщения — строки; `output` —
  массив элементов reasoning/message/function_call/function_call_output).
- История сохраняется на стороне клиента тем же путём, что и UI:
  `POST /api/v1/chats/{id}` с `history.messages` (словарь «id сообщения →
  сообщение»; список в этой сборке не принимается — 500). Цепочка
  `parentId`/`childrenIds` восстанавливается сервером.
- Экспорт: `GET /api/v1/chats/all` — NDJSON (объект на чат, потоково).
- Перезапуск контейнеров историю не теряет (проверено этапом 5).
- Тестовые чаты и загруженные файлы этапов 6–13 удалены на этапе 14 после
  приёмки; в БД остались только пользовательские файлы (не трогаются при
  очистке).

## 9. Веб-поиск и анализ страниц

- **Поиск**: SearXNG без API-ключей, движки встроенные, лимитер включён
  (`config/searxng/settings.yml`). 403 от движка duckduckgo — нормальный
  частичный сбой, остальные движки отвечают.
- **Инструменты** (`search_web`, `fetch_url`) регистрируются только при
  `web.search.enable=true` + `features.web_search=true` в запросе
  (tools.py:1002–1010).
- **Исполнение инструментов** происходит только в контексте сохранённого чата:
  `event_emitter` создаётся лишь при наличии `chat_id`+`message_id`
  (middleware.py:3573). «Голый» `POST /api/chat/completions` отдаёт
  `tool_calls` наружу без исполнения. Путь UI (новый чат: `parent_id: null` +
  `id` + `user_message` + `session_id`, без `chat_id`) запускает фоновый run, в
  котором цикл инструментов отрабатывает полностью, а результаты ложатся в
  `chat_message`.
- **Анализ страницы**: `fetch_url` (tools/builtin.py:292) →
  `get_content_from_url` (retrieval/utils.py:169) → `get_web_loader`: при
  `web.loader.engine=''` выбирается `SafeWebBaseLoader` (BeautifulSoup+lxml
  внутри контейнера). SSRF-защита: `validate_url` + проверка адреса на этапе
  соединения. Внешние загрузчики (playwright/firecrawl/tavily) не
  используются. Обрезка выдачи — `web.fetch.max_content_length` (сейчас не
  задана).
- Отдельная проверка экстрактора без чата: `POST /api/v1/retrieval/process/url`.
  Известная особенность: часть крупных сайтов (например, en.wikipedia.org)
  отдаёт 403 бот-защитой — это не дефект стека.

## 10. Безопасность

- Секреты только в `.env` (600) и БД; в документацию и репозиторий не
  выносятся.
- API-ключ `OWUI_API_KEY` — для административного API (в БД, таблица `api_key`).
  Отзыв: удалить строку из таблицы либо выставить `auth.enable_api_keys=false`.
- Регистрация публичным закрыта (`ENABLE_SIGNUP=false`); первый
  зарегистрированный пользователь получает роль admin;
  `DEFAULT_USER_ROLE=pending`.
- docgen изолирован дополнительно: `cap_drop: ALL`, корневая ФС только для
  чтения, рабочая область tmpfs, `no-new-privileges`; ссылки на скачивание
  подписаны HMAC-SHA256 (TTL 24 ч), любая ошибка проверки — 403.
- tts изолирован так же, как docgen (`cap_drop: ALL`, `read_only`, tmpfs `/tmp`,
  `no-new-privileges`, non-root uid 1000). При этом он вообще не публикует
  порты — доступен только из сети `ai` по имени `tts:8000`. Секретов в
  контейнере нет (env — только дефолты базового образа; монтирование — только
  модель, ro). Вход ограничен `TTS_MAX_INPUT_CHARS` (20000 знаков, 400 при
  превышении), синтез сериализован (один воркер uvicorn + `threading.Lock`) —
  этап 27.
- GPU-контейнеры `whisper` и `comfyui` (запускаются llama-swap, раздел 14)
  изолированы тем же набором: `--cap-drop ALL`, `no-new-privileges`, публикация
  порта только на loopback (`-p 127.0.0.1:${PORT}`). У whisper дополнительно
  `--read-only` + `--tmpfs /tmp`, каталог модели монтируется `:ro` (PLAN B1/B3,
  2026-12-30). У comfyui запись возможна только в смонтированные
  `data/comfyui/*`.
- Наружу из stacks торчит только 443 (Caddy) + loopback 3000 и loopback 8090
  (docgen); postgres/valkey/searxng/docling/tts наружу не опубликованы;
  llama-swap слушает только loopback `127.0.0.1:9931` (доступ из контейнеров —
  через llm-relay).
- HSTS, `X-Content-Type-Options: nosniff`, `Referrer-Policy` задаёт Caddy.
- Сертификат самоподписанный: браузер показывает предупреждение, пока корневой
  сертификат не добавлен в доверенные (см. RUNBOOK).

## 11. Бэкап и восстановление

Оперативные команды — в `docs/RUNBOOK.md` (разделы 5–6). Состав резервной
копии: `pg_dump` базы `openwebui` (~3,3 МБ без сжатия), каталог `data/openwebui`
(включая кэш эмбеддинг-модели — обязателен при `OFFLINE_MODE=true`), `.env`,
`config/searxng`. Каталог `data/gen` (сгенерированные документы) в копию не
входит — файлы временные, живут 24 ч. Целостность проверена 2026-12-21 (этап 9):
дамп развёрнут в отдельную базу, количество строк
`chat`/`chat_message`/`user`/`config` совпало с рабочей (2/4/1/433), длинные
сообщения восстановлены без потерь.

## 12. Чтение изображений, видео и аудио

Модель `qwen4-35b-a3b-ud-iq4-xs` мультимодальна: она читает изображения, видео
и речь через три независимых пути. Возможности включаются точечно в строке-
переопределении модели (таблица `model`, `meta.capabilities`). Глобальный
`models.default_metadata` не используется — чтобы не задеть `qwen3-coder-next`
без vision-энкодера.

### Изображения

- Энкодер — `mmproj-BF16.gguf` (CLIP, `qwen3vl_merger`), загружен вместе с
  воркером (`--image-min-tokens 1024`, `--no-mmproj-offload` в его параметрах).
  Картинка кодируется на CPU: ~35 с и ~1094 токена промпта для 640×480 (этап 10).
- Возможность `vision` истинна по умолчанию — отдельная настройка не
  потребовалась.

### Видео

- Для mp4 при `video_input=true` видео раскладывается на кадры встроенным путём
  mtmd (llama.cpp): прореживание до 2 кадров/с с ограничением [4, 768] кадров,
  равномерный выбор по всей длительности, размер кадра под бюджетом пикселей
  ≈25,2 млн. Визуальные токены упираются в потолок ≈12–13 тыс. независимо от
  длины видео (клип 60 с — ≈12,2 тыс.; 8 мин — ≈13,1 тыс.). При
  `--ctx-size 100096` история чата не вытесняется (этапы 11, 13). Отдельная
  функция прореживания кадров не понадобилась.
- Контейнеры, которые `get_media_capability` не распознаёт как видео (например,
  mkv), кадровым путём не идут — для них работает транскрибация (ниже).
- Загрузка mp4 в чат требует явного `;type=video/mp4`: иначе curl подставляет
  `application/octet-stream` и гейт `get_media_capability` файл не пропускает.

### Аудио и видео с речью (транскрибация)

Полная картина по аудио (транскрибация + синтез речи, замеры, конфиг) — в
разделе 15.

- Движок — внешний GPU-контейнер `whisper` под управлением llama-swap (этап 35):
  `audio.stt.engine=openai`, `audio.stt.openai.api_base_url=http://host.docker.internal:9931/upstream/whisper/v1`,
  `audio.stt.model=large-v3-turbo` (faster-whisper 1.2.1 fp16, RTF ~0,07);
  русский форсируется сервером (`WHISPER_LANGUAGE=ru` — дефолт образа).
  Локальный whisper внутри OWUI (модель `small`) с этапа 35 не используется.
  `audio.stt.supported_content_types = ["audio/*", "video/*"]` — без изменений.
- Транскрибация идёт в фоне при загрузке файла; результат ложится в
  `document_chunk` (коллекция `file-<file_id>`) и внедряется в контекст через
  RAG.
- Приоритет пути («один путь на тип»): для mp4 при `video_input=true` модель
  видит кадры, а транскрипт исключается из инъекции (`media_file_ids`); для
  mkv/mp3 внедряется транскрипт. Для видео с речью транскрипционный путь
  экономнее по контексту: ~160 знаков транскрипта против +~865 токенов за кадры
  14-секундного видео.

### Включение возможностей модели

Строка-переопределение `qwen4-35b-a3b-ud-iq4-xs` (создана через
`POST /api/v1/models/create` с `base_model_id: null`) содержит
`meta.capabilities = {"video_input": true, "file_context": true}`.
`file_context` обязателен: без него RAG-инъекция текста файлов полностью
пропускается для модели с нативным function calling (этап 12). Обновление кэша
моделей — `GET /api/models?refresh=true`.

Дополнительно с 2026-12-24 (миграция на llama-swap, `docs/PLAN-llama-swap.md`)
есть выделенная VLM `qwen3-vl-8b` — для видео, массовых зрительных сессий и
максимального качества восприятия (энкодер на GPU). Текстовые модели сохраняют
mmproj для «зрения без свапа» (см. раздел 7). Для неё заведена вторая строка-
переопределение (`base_model_id: null`, `params: {}` — поле обязательно, без
него 422) с теми же capabilities `{"video_input": true, "file_context": true}`.
Проверено (этап 4): изображение → верный ответ, три кадра → верный порядок;
VRAM 22,4–22,7 ГиБ при `ctx-size 131072`.

### Закрепление образа Open WebUI

Образ OWUI закреплён релизным тегом версии:
`ghcr.io/open-webui/open-webui:${OWUI_VERSION:-0.14.3}` (бэкенд сообщает версию
`0.14.3` через `/api/config`). Раньше (этап 14, до 2026-12-21) образ закреплялся
дайджестом `sha256:f910de1a…` (сборка от 2026-12-19, git-ревизия `8f8ff29b`) —
этот дайджест соответствует тегу `main`; у релизного тега `0.14.3` иной дайджест
(`sha256:49abb55a…`) — та же версия приложения, но отдельная сборка.
Обновление выполняется осознанно: через переменную `OWUI_VERSION` в `.env` либо
правкой `docker-compose.yml`; данные лежат на bind mount хоста, поэтому смена
образа историю не затрагивает.

## 13. Чтение документов (Docling)

- Конвертер — `ghcr.io/docling-project/docling-serve:${DOCLING_VERSION:-v1.43.0}`;
  слушает `5001` только внутри сети `ai`, наружу не публикуется. Healthcheck —
  `http://127.0.0.1:5001/health` (первый старт до ~90 с).
- Включение (этап 17, значения в БД): `rag.content_extraction_engine=docling`;
  `rag.file.allowed_extensions` — 53 расширения; `rag.file.max_size` — 500 МБ
  (10 → 25 МБ 2026-12-23 → 500 МБ 2026-12-29; изменено через API
  `POST /api/v1/retrieval/config/update`).
- Путь: OWUI (DoclingLoader) → `http://docling:5001/v1/convert/file/async` →
  markdown → индексация в RAG как обычно. Текст (.txt/.log/.csv/.yaml и т.п.)
  через Docling не проходит — его читает встроенный загрузчик OWUI.
- Модели Docling запечены в образ
  (`/opt/app-root/src/.cache/docling/models`) — отдельная загрузка при старте
  не требуется.

## 14. Генерация документов (docgen)

- Локальный образ `web-ai-chat-docgen:1.0` (сборка из корневого контекста,
  dockerfile `apps/docgen/Dockerfile`): FastAPI + MCP-сервер (Streamable HTTP,
  эндпоинт `/mcp`). Зависимости запечены в образ при сборке — загрузки в сети
  на этапе выполнения не нужны. При этом контейнер не изолирован от сети:
  исходящий трафик на уровне сети не ограничен (план улучшений B2; то же
  наблюдение для tts — раздел 15).
- Инструменты (этап 19): `gen_ping`, `create_docx`, `create_xlsx`,
  `create_pptx`, `create_pdf`, `export_txt`. Регистрация в OWUI (этап 19):
  MCP-сервер в таблице `config` (`tool_server.connections`, URL
  `http://docgen:8090/mcp`); в запросе чата — `tool_ids: ["server:mcp:docgen"]`.
- Файлы пишутся в `/gen` (bind mount `./data/gen` на хосте). Скачивание —
  `GET /gen/<файл>?exp=<unix>&token=<HMAC-SHA256>` (ключ `DOCGEN_SIGNING_KEY`,
  TTL 24 ч), через Caddy `handle /gen/*` → `127.0.0.1:8090`; любая ошибка
  проверки — 403.
- Автоочистка: раз в час удаляются файлы старше 24 ч. Параметры приложения
  (`DOCGEN_CLEANUP_INTERVAL_SECONDS`, `DOCGEN_MAX_AGE_SECONDS`,
  `DOCGEN_LINK_TTL_SECONDS`, `DOCGEN_GEN_DIR`) заданы значениями по умолчанию
  в коде приложения; compose передаёт только `DOCGEN_SIGNING_KEY` (обязателен)
  и `DOCGEN_PUBLIC_BASE_URL`.
- Изоляция: `cap_drop: ALL`, `read_only`, tmpfs `/tmp`, `no-new-privileges`,
  пользователь non-root (uid 1000 — совпадает с пользователем хоста, поэтому
  bind mount `./data/gen:/gen` доступен записи), только сеть `ai`; публикация
  на loopback `127.0.0.1:8090`.

## 15. Аудио: транскрибация и синтез речи

- **Транскрибация (STT)** — GPU-контейнер `web-ai-chat-whisper` (faster-whisper
  1.2.1, large-v3-turbo fp16) под управлением llama-swap (этап 35, 2026-12-29);
  движок OWUI — `openai` (`audio.stt.engine=openai`,
  `api_base_url=http://host.docker.internal:9931/upstream/whisper/v1`,
  `model=large-v3-turbo`, ключ-заглушка). Модель предзагружена в
  `data/whisper/models` — в рантайме ничего не скачивается. Русский форсируется
  сервером (`WHISPER_LANGUAGE=ru` — дефолт образа). Прежний локальный whisper
  `small` внутри open-webui (CPU, RTF ~0,33; находка о форсировании языка —
  этап 26, запрос `fa2d4a2e`: 34 с аудио → `my` с вероятностью 0,90) с этапа 35
  не используется; env `WHISPER_LANGUAGE` у open-webui сохранён для отката.
  Кнопка микрофона в браузере по-прежнему бьёт в
  `POST /api/v1/audio/transcriptions` (webm/opus, гейт
  `audio.stt.allowed_extensions`); файлы транскрибируются в фоне при загрузке
  → `document_chunk` → RAG (путь и приоритеты — раздел 12). Замеры: 98,4 с
  аудио → 7,1 с (RTF ~0,07); холодный старт ~10–20 с. VRAM-стена та же, что у
  ComfyUI: swap выгружает чат-LLM на время транскрибации и возвращает её после
  `globalTTL`.
- **Синтез (TTS)** — сервис `tts`: локальный образ `web-ai-chat-tts:1.0`
  (сборка из корневого контекста, dockerfile `apps/tts/Dockerfile`, закреплён
  ID образа; база `python:3.12-slim`, `piper-tts==1.9.2` закреплён строго —
  версия этапа 23; снимок зависимостей `requirements.lock.txt`). Движок — Piper
  (решение этапа 23: единственный реализуемый русский кандидат — MeloTTS не
  имеет ru-модели, F5-TTS обучен на английском и под несвободной лицензией
  CC-BY-NC). Голос `ru_RU-dmitri-medium` — единственный ru_RU в
  `rhasspy/piper-voices`; смонтирован из `data/tts/` только для чтения (61 МБ,
  `.onnx` + `.onnx.json`, контрольные суммы — в PLAN.md, этап 24); в рантайме
  ничего не скачивается.
- **API сервиса**: `POST /v1/audio/speech` (`{model, voice, input}` →
  WAV-байты), `GET /v1/models`, `/v1/voices`, `/health`; алиасы `/v1/audio/models`
  и `/v1/audio/voices` — OWUI 0.14.3 подтягивает списки с `{base}/audio/models`
  (откат — `/models`) и `{base}/audio/voices` (отката нет — при ошибке молча
  подставляет дефолты OpenAI; находка этапа 24). Валидация: неизвестная модель,
  неизвестный голос, пустой ввод, `response_format != wav`, ввод длиннее
  `TTS_MAX_INPUT_CHARS` → 400 с внятным сообщением.
- **Подключение к OWUI** (этап 25): `audio.tts.engine=openai`,
  `audio.tts.openai.api_base_url=http://tts:8000/v1`,
  `audio.tts.openai.api_key` — ключ-заглушка (сервис его не проверяет, но
  заголовок `Authorization` обязателен), `audio.tts.model` =
  `audio.tts.voice` = `ru_RU-dmitri-medium`, `audio.tts.split_on=punctuation`
  (резка длинных ответов по знакам препинания). OWUI сам транскодирует WAV →
  mp3 (ffmpeg) и кладёт в кэш `data/openwebui/cache/audio/speech/<sha256>.mp3`
  + `.json` (ключ — sha256 от `{engine, payload}`); **автоочистки у кэша нет**
  (проверено по исходникам 0.14.3: только запись, `SPEECH_CACHE_DIR`), чистка
  ручная — RUNBOOK. Каталог кэша создаётся только на старте контейнера OWUI
  (`mkdir` на уровне модуля), поэтому после ручной очистки его нужно
  пересоздавать `mkdir -p` (иначе озвучивание падает с ошибкой ffmpeg).
  Кэш-хит — ~0,03 с против ~0,4 с первого запроса.
- **Производительность и лимиты**: cpuset `8-15,24-31` (общий со стеком —
  конкурирует с эмбеддингами RAG; ограничение этапа 27: конкурентность — одна
  генерация за раз: один воркер uvicorn + `threading.Lock`, плановый диапазон
  1–2 воркера соблюдён). Скорость: ~0,33 с на 5,49 с аудио (~16× реального
  времени, этап 24); загрузка модели на старте ~0,5 с, контейнер healthy через
  ~8 с (`start_period: 15s`, голос грузится eagerly в lifespan). Лимит входа —
  `TTS_MAX_INPUT_CHARS` (env, дефолт 20000 знаков; передаётся из `.env` через
  compose).
- **Изоляция** (этап 27): порты не публикуются, единственная сеть `ai`,
  `cap_drop: ALL`, `read_only`, tmpfs `/tmp`, `no-new-privileges`, non-root
  (uid 1000), `restart: unless-stopped`; секретов в контейнере нет (env — только
  дефолты базового образа, монтирование — только модель ro). Пробы: valkey —
  NOAUTH, API OWUI без ключа — 401, postgres — TCP доступен, учётных данных нет;
  egress в интернет возможен на уровне сети — то же наблюдение, что у docgen
  (PLAN.md, раздел 7).
- **Лицензии**: Piper — GPL; голос `ru_RU-dmitri-medium` — CC-BY (каталог
  `rhasspy/piper-voices`).

## 16. Генерация изображений (ComfyUI)

- Контейнер `web-ai-chat-comfyui:1.0` (локальная сборка `./apps/comfyui`:
  ComfyUI v0.50.0 + нода city96/ComfyUI-GGUF, не-root uid 1000) управляется
  llama-swap как `unlisted` docker-run модель `comfyui` (раздел 7): ленивый
  старт по запросу, выгрузка LLM ради VRAM, откат по `globalTTL` (300 с) после
  закрытия WS. В docker-compose сервис не входит (убран 2026-12-29); образ
  пересобирается вручную `docker build -t web-ai-chat-comfyui:1.0 apps/comfyui`.
- Модель — Flux.1-schnell Q8 GGUF (~18,2 ГБ в `data/comfyui/models/`: unet
  `flux1-schnell-Q8_0.gguf` ~12,7 ГБ, t5xxl fp8 ~4,9 ГБ, clip_l ~0,25 ГБ,
  `ae.safetensors` ~0,34 ГБ). Q8 выбран потому, что fp16-чекпоинт (23,8 ГБ) не
  помещается в 24 ГБ VRAM вместе с остальными компонентами конвейера.
- Workflow — `apps/comfyui/workflows/flux-schnell-txt2img.json` (UnetLoaderGGUF
  → DualCLIPLoader (flux) → VAELoader → KSampler: 4 шага, cfg 1.0,
  euler/simple, 1024×1024); копия тела хранится в БД —
  `images.connections[].config.workflow` (клиент OWUI шлёт именно её).
  Генерация 1024×1024 ≈ 15 с, пик VRAM ~20 ГиБ.
- Подключение OWUI (этап 31): `image_generation.enable=true`,
  `images.connections` — тип `comfyui`, url
  `http://host.docker.internal:9931/upstream/comfyui` (через llm-relay;
  `apps/relay/nginx.conf` пробрасывает WS-upgrade), модель по умолчанию
  `flux1-schnell-Q8_0.gguf`. Префикс `/api` в url добавлять НЕЛЬЗЯ — сломаются
  WS `/ws?clientId=...` и загрузка изображений; предупреждения deprecation
  (маршруты без `/api`) безвредны (RUNBOOK §9).
- Инструмент чата — встроенный `generate_image` (OWUI 0.14.3): предлагается
  модели при `image_generation.enable=true`, capability модели и features
  запроса `image_generation`; вызывает тот же конвейер, что и
  `POST /api/v1/images/generations`.
- VRAM-координация и процедура — RUNBOOK §9; замеры и инциденты (OOM-kill
  ComfyUI при `--cache-ram 65536` у LLM) — RUNBOOK §9 и PLAN.md, этапы 31–32.
- Порты: контейнер слушает 8188 внутри; доступ — только через swap и релей.
  НАХОДКА (2026-12-29, этап 33): `cmd` в конфиге swap использует
  `-p ${PORT}:8188` без адреса — docker биндит 0.0.0.0, т.е. во время жизни
  контейнера (генерация + TTL) порт доступен из LAN, хотя у ComfyUI нет
  аутентификации. Исправлено 2026-12-30 (PLAN B1): в конфиге swap —
  `-p 127.0.0.1:${PORT}:8188` (и аналогично у `whisper`); вступит в силу при
  следующем запуске контейнеров через swap.