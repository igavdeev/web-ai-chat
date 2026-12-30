"""Общая настройка тестов (PLAN E1).

Зависимости ставятся в tests/.deps (pip --target, системный Python не
трогается); тяжёлые модели (faster-whisper, piper-tts) подменяются заглушками —
smoke-кейсы не требуют ни GPU, ни моделей. Каталоги данных и temp-файлы —
во временной директории сессии, удаляется в конце.
"""

import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parents[1]
DEPS = REPO / "tests" / ".deps"
if str(DEPS) not in sys.path:
    sys.path.insert(0, str(DEPS))

# apps/common — общий каркас сервисов (servicekit, C2/D3 плана улучшений):
# app.py сервисов импортируют его как верхний модуль (в образах — /app/servicekit.py).
if str(REPO / "apps" / "common") not in sys.path:
    sys.path.insert(0, str(REPO / "apps" / "common"))

# Временные каталоги сессии: /gen docgen, TMPDIR whisper, модели tts
TMP_ROOT = Path(tempfile.mkdtemp(prefix="web-ai-chat-tests-"))
GEN_DIR = TMP_ROOT / "gen"
TMP_TMP_DIR = TMP_ROOT / "tmp"
GEN_DIR.mkdir()
TMP_TMP_DIR.mkdir()

os.environ["DOCGEN_SIGNING_KEY"] = "test-signing-key-0123456789abcdef"
os.environ["DOCGEN_GEN_DIR"] = str(GEN_DIR)
os.environ["DOCGEN_PUBLIC_BASE_URL"] = "http://127.0.0.1:8090"
os.environ["WHISPER_MODEL_DIR"] = str(TMP_ROOT / "whisper-models")
os.environ["WHISPER_MODEL"] = str(TMP_ROOT / "whisper-models" / "fake-model")
os.environ["TTS_MODEL_DIR"] = str(TMP_ROOT / "tts-models")
os.environ["TMPDIR"] = str(TMP_TMP_DIR)
tempfile.tempdir = str(TMP_TMP_DIR)  # зафиксировать до первого tempfile-вызова

# Заглушки тяжёлых зависимостей: from X import Y отработает через getattr
for _name in ("faster_whisper", "piper_tts"):
    sys.modules.setdefault(_name, MagicMock(name=_name))


def _load_app(module_name: str, rel_path: str):
    """Импортировать модуль приложения по пути (apps/*/app.py — не пакеты)."""
    spec = importlib.util.spec_from_file_location(module_name, REPO / rel_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


# docgen — пакет apps/docgen/docgen (D1 плана улучшений): apps/docgen добавляется
# в sys.path, модуль импортируется после настройки окружения (config читает
# переменные при импорте).
if str(REPO / "apps" / "docgen") not in sys.path:
    sys.path.insert(0, str(REPO / "apps" / "docgen"))
docgen = importlib.import_module("docgen.server")
whisper = _load_app("whisper_app", "apps/whisper/app.py")
tts = _load_app("tts_app", "apps/tts/app.py")


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TMP_ROOT, ignore_errors=True)
