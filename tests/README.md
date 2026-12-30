# Тесты (PLAN E1)

Смоук-тесты трёх приложений (`docgen`, `whisper`, `tts`) без контейнеров:
httpx `ASGITransport` вызывает ASGI-приложения напрямую.

## Запуск

Зависимости ставятся в `tests/.deps` (отдельный каталог, не затрагивает
системный Python и venv на хосте недоступен):

```bash
python3 -m pip install --target tests/.deps -r tests/requirements-test.txt
PYTHONPATH=tests/.deps python3 -m pytest
```

Ожидается `25 passed`. Скрипт `tests/.deps/bin/pytest` не использовать —
он не находит `_pytest` без `PYTHONPATH`.

## Устройство

- `conftest.py` — добавляет `tests/.deps` в `sys.path`, создаёт временный
  каталог (`TMP_ROOT`) с подкаталогами `gen/` и `tmp/`, выставляет переменные
  окружения (`DOCGEN_SIGNING_KEY`, `DOCGEN_GEN_DIR`, `WHISPER_MODEL_DIR`,
  `TTS_MODEL_DIR` и др.), подменяет тяжёлые ML-пакеты заглушками
  (`faster_whisper`, `piper_tts` через `sys.modules`) и загружает приложения
  через `importlib` (`docgen`, `whisper`, `tts` — модули приложения).
- `test_docgen.py` — `/health`, полный MCP-сценарий одним тестом (ping;
  создание всех 5 форматов с проверкой содержимого; дубли имён → суффикс `-2`;
  правки docx/txt; ошибки «нет источника» и «два источника»), скачивание по
  HMAC-ссылке: верный токен, подделанный, просроченный, без токена, имя вне
  `SAFE_NAME_RE`.
- `test_whisper.py` — `/health` (503 до загрузки модели, 200 после),
  `/v1/audio/transcriptions`: 503 без модели, 400 на неподдерживаемый
  `response_format` (до транскрибации), 422 без файла, 413 при превышении
  `WHISPER_MAX_UPLOAD_BYTES` (+ временный файл удаляется), 200 для text/json/
  verbose_json.
- `test_tts.py` — `/v1/audio/speech`: 400 на неизвестную модель/голос/формат,
  пустой ввод, превышение `TTS_MAX_INPUT_CHARS`; 503 без модели; 200 WAV
  (проверка через `wave`); формы `/v1/models` и `/v1/voices`.

## Линтинг (PLAN E1-lint)

ruff (конфиг — `ruff.toml` в корне репозитория) по `apps/` и `tests/`:

```bash
python3 -m pip install --target tests/.deps ruff   # если ещё не установлен
tests/.deps/bin/ruff check apps tests
tests/.deps/bin/ruff format --check apps tests
```

Перед коммитами подключён pre-commit (`.pre-commit-config.yaml`, хуки
ruff-check/ruff-format). Активация: `pip install pre-commit && pre-commit install`.
Без pre-commit — запускать команды выше вручную.

## Особенности docgen-тестов

MCP-сценарии объединены в один тест (`test_mcp_tools_suite`) намеренно:
lifespan родительского приложения поднимает anyio task group менеджера MCP-
сессий, а объект `MCPServer` живёт на уровне модуля. Повторный вход в lifespan
с новым event loop (pytest-asyncio заводит свой loop на каждый тест) падает,
а выход из cancel scope в другой задаче запрещён anyio. Поэтому вход и выход
из lifespan выполняются в одном задании внутри одного теста.

Base URL для MCP — `http://127.0.0.1:8090`: `TransportSecurityMiddleware`
допускает только `allowed_hosts` из конфига приложения.