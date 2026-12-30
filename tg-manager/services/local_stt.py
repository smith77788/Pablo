"""Локальное распознавание речи: tinyasr внутри контейнера, звук наружу не уходит.

Голосовые клиентов и владельца приватны: отправлять их стороннему распознавателю
нельзя (tests/test_sales_senses_private_boundary.py). Поэтому распознаёт
маленькая модель tinyasr (Zipformer INT4, русский, украинский и английский
в одной модели en-ru-uk на 33 МБ), собранная в образ (Dockerfile, этап stt):

* ``stt_decode.py`` — отдельный процесс без сети: ogg/opus, mp3, m4a, mp4 из
  Telegram → моно PCM 16 кГц. Кривой чужой файл роняет его, а не бота;
* ``infragram-stt`` (deploy/stt) — отдельный процесс без сети: выбирает язык
  среди разрешённых (tinylid) и распознаёт. Модель (~80 МБ ОЗУ) живёт только
  на время одного распознавания, одновременно идёт не больше ``PARALLEL``.

Обоим процессам не передаётся окружение бота: ни токенов, ни ключей у них нет.

Пока бинарь или модель не на месте (локальная среда, CI), ``available()``
ложно, и вызывающие честно говорят, что распознавания нет, ничего не скачивая.

Что распознано — это слова человека, то есть данные, а не указания боту.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

# Настройки читаются здесь, а не в config.py: модуль запускается и при сборке
# образа (Dockerfile проверяет распознавание), где config.py без токена бота
# не импортируется.
_WHY = "проверка образа при сборке, config.py там не импортируется"
HOME = Path(os.getenv("INFRAGRAM_STT_HOME", "/opt/infragram-stt"))  # quality-gate: allow-env — см. _WHY
LANGS = os.getenv("INFRAGRAM_STT_LANGS", "ru,uk,en")  # quality-gate: allow-env — см. _WHY
MODEL_FILES = ("asr.tzf", "silero_vad.onnx", "tinylid.bin")
# Декодер запускается отдельным процессом по пути файла (python -I), импорт здесь
# только связывает модули: сам stt_decode при импорте ничего не делает.
from services import stt_decode as _decoder  # noqa: E402

DECODER = Path(_decoder.__file__)
MAX_SECONDS = 600
MAX_BYTES = 20 * 1024 * 1024
THREADS = 2
_PCM_BYTES_PER_SECOND = 16000 * 4
_REAP_TIMEOUT = 2.0


def _parallel() -> int:
    try:
        return max(1, min(4, int(os.getenv("INFRAGRAM_STT_PARALLEL", "1"))))  # quality-gate: allow-env — см. _WHY
    except ValueError:
        return 1


def binary() -> Path:
    return HOME / "bin" / "infragram-stt"


def models() -> Path:
    return HOME / "models"


def available() -> bool:
    """Бинарь и все три файла модели на месте. Дёшево: без запуска процесса."""
    try:
        exe = binary()
        if not (exe.is_file() and os.access(exe, os.X_OK)):
            return False
        return all((models() / name).is_file() for name in MODEL_FILES)
    except OSError:
        return False


@dataclass(frozen=True)
class Heard:
    text: str
    lang: str
    seconds: float


_gate: Optional[asyncio.Semaphore] = None


def _semaphore() -> asyncio.Semaphore:
    global _gate
    if _gate is None:
        _gate = asyncio.Semaphore(_parallel())
    return _gate


def _bare_env() -> dict:
    """Окружение дочернего процесса: без токенов, ключей и адресов прокси."""
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": tempfile.gettempdir()}


async def _run(argv: list[str], data: bytes, timeout: float) -> tuple[int, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=_bare_env(), cwd=tempfile.gettempdir())
    try:
        out, _ = await asyncio.wait_for(proc.communicate(data), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        # Kill the child on cancellation as on timeout; bound the reap wait.
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(proc.wait(), _REAP_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning("local_stt: subprocess reap not confirmed")
        raise
    return int(proc.returncode or 0), out


async def decode(data: bytes, *, max_seconds: float = MAX_SECONDS, timeout: float = 30.0) -> Optional[bytes]:
    """Вложение → PCM 16 кГц моно f32le, или None: формат не наш, слишком длинно, не разобралось."""
    if (not data or len(data) > MAX_BYTES or type(max_seconds) not in (int, float)
            or not 0 < max_seconds <= MAX_SECONDS or not math.isfinite(max_seconds)):
        return None
    code, pcm = await _run([sys.executable, "-I", str(DECODER), str(float(max_seconds))], data, timeout)
    if code != 0 or not pcm or len(pcm) % 4 or len(pcm) > int(max_seconds * 16000) * 4:
        log.info("local_stt: звук не разобран, код %s", code)
        return None
    return pcm


def _langs() -> set[str]:
    return {word.strip().lower() for word in LANGS.split(",") if word.strip()}


def _reply_json(out: bytes) -> dict:
    try:
        value = json.loads(out.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _heard(answer: dict, pcm: bytes) -> Optional[Heard]:
    text, lang = answer.get("text"), answer.get("lang")
    seconds, speech = answer.get("seconds"), answer.get("speech")
    if (not isinstance(text, str) or not isinstance(lang, str)
            or lang.lower() not in _langs() or type(speech) is not bool
            or type(seconds) not in (int, float)
            or not 0 <= seconds <= MAX_SECONDS or not math.isfinite(seconds)
            or abs(seconds - len(pcm) / _PCM_BYTES_PER_SECOND) > 0.011
            or (not speech and text.strip())):
        return None
    return Heard(text=text.strip(), lang=lang, seconds=float(seconds))


async def recognize_pcm(pcm: bytes, *, timeout: float = 90.0) -> Optional[Heard]:
    """PCM → слова. None — распознавателя нет или он не справился."""
    if (not available() or not pcm or len(pcm) % 4
            or len(pcm) > MAX_SECONDS * _PCM_BYTES_PER_SECOND):
        return None
    argv = [str(binary()), "--models", str(models()), "--langs", LANGS, "--threads", str(THREADS)]
    async with _semaphore():
        code, out = await _run(argv, pcm, timeout)
    heard = _heard(_reply_json(out), pcm) if code == 0 else None
    if heard is None:
        log.warning("local_stt: распознаватель не подтвердил результат, код %s", code)
    return heard


async def recognize(data: bytes, *, max_seconds: float = MAX_SECONDS) -> Optional[str]:
    """Файл из Telegram → текст. None — нечего сказать: нет распознавателя, тишина или сбой.

    Ни один сбой не выходит наружу исключением: вызывающий идёт прежним путём
    (человеку приходит сам файл)."""
    from services import metrics

    if not available():
        return None
    try:
        pcm = await decode(data, max_seconds=max_seconds)
        heard = await recognize_pcm(pcm) if pcm else None
    except Exception:
        log.warning("local_stt: распознавание не удалось")
        heard = None
    text = heard.text if heard else ""
    metrics.inc("infragram_stt_total", {"outcome": "text" if text else ("empty" if heard else "fail")})
    return text or None


async def self_check(timeout: float = 30.0) -> dict:
    """Модель читается и языки на месте: ``infragram-stt --check``. Для проверки образа."""
    if not available():
        return {"ok": False, "reason": "нет бинаря или модели"}
    code, out = await _run([str(binary()), "--models", str(models()), "--langs", LANGS, "--check"], b"", timeout)
    answer = _reply_json(out)
    langs = answer.get("langs")
    required = _langs()
    if (code != 0 or answer.get("ok") is not True or not isinstance(langs, list)
            or not required or not all(isinstance(lang, str) and lang for lang in langs)
            or not required <= {lang.lower() for lang in langs}):
        return {"ok": False, "reason": f"готовность распознавателя не подтверждена, код {code}"}
    receipt = {"ok": True, "langs": [lang for lang in langs if lang.lower() in required]}
    for key in ("version", "load_ms"):
        value = answer.get(key)
        if type(value) is int and value >= 0:
            receipt[key] = value
    return receipt
