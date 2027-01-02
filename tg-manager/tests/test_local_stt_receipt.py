"""Local STT receipt and process lifecycle; synthetic stdout and local child only."""
import asyncio
import json
import logging
import sys
from unittest.mock import AsyncMock

import pytest
from services import local_stt

PCM = b"\0" * 64000
MARKER = "SYNTHETIC_PRIVATE_STT_DIAGNOSTIC"
VALID = {"text": "слова", "lang": "ru", "speech": True, "seconds": 1.0}


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(local_stt, "available", lambda: True)
    monkeypatch.setattr(local_stt, "LANGS", "ru,uk,en")
    monkeypatch.setattr(local_stt, "_gate", None)


@pytest.mark.parametrize("answer", [
    {"text": {"payload": MARKER}, "lang": "ru", "speech": True, "seconds": 1},
    {**VALID, "speech": False},
    {**VALID, "speech": 1},
    {**VALID, "seconds": True},
    {**VALID, "seconds": float("nan")},
    {**VALID, "seconds": float("inf")},
    {**VALID, "seconds": -1},
    {**VALID, "seconds": 2},
    {**VALID, "seconds": 601},
    {**VALID, "seconds": 10 ** 400},
    {**VALID, "seconds": MARKER},
    {**VALID, "lang": "xx"},
    {"text": "слова", "lang": "ru", "seconds": 1},
    ["text", "слова"],
])
def test_malformed_native_receipt_is_not_speech(ready, monkeypatch, answer):
    run = AsyncMock(return_value=(0, json.dumps(answer).encode()))
    monkeypatch.setattr(local_stt, "_run", run)
    assert asyncio.run(local_stt.recognize_pcm(PCM)) is None
    run.assert_awaited_once()


@pytest.mark.parametrize("speech,text", [(True, "слова"), (True, ""), (False, "")])
def test_valid_speech_and_silence_receipts(ready, monkeypatch, speech, text):
    answer = {**VALID, "text": text, "speech": speech, "seconds": 1}
    monkeypatch.setattr(local_stt, "_run", AsyncMock(return_value=(0, json.dumps(answer).encode())))
    got = asyncio.run(local_stt.recognize_pcm(PCM))
    assert got == local_stt.Heard(text=text, lang="ru", seconds=1.0)


@pytest.mark.parametrize("code,answer", [
    (0, {"ok": "false", "langs": ["ru", "uk", "en"]}),
    (0, {"ok": True}),
    (0, {"ok": True, "langs": ["ru"]}),
    (0, {"ok": True, "langs": ["ru", "uk", "en", 1]}),
    (2, {"error": MARKER}),
    (0, []),
])
def test_self_check_requires_a_valid_receipt(ready, monkeypatch, code, answer):
    monkeypatch.setattr(local_stt, "_run", AsyncMock(return_value=(code, json.dumps(answer).encode())))
    result = asyncio.run(local_stt.self_check())
    assert result["ok"] is False
    assert MARKER not in repr(result)


def test_valid_self_check_does_not_forward_unknown_fields(ready, monkeypatch):
    answer = {"ok": True, "langs": ["ru", "uk", "en", MARKER], "version": 1, "load_ms": 20,
              "unexpected": MARKER}
    monkeypatch.setattr(local_stt, "_run", AsyncMock(return_value=(0, json.dumps(answer).encode())))
    assert asyncio.run(local_stt.self_check()) == {
        "ok": True, "langs": ["ru", "uk", "en"], "version": 1, "load_ms": 20}


def test_decode_rejects_malformed_pcm_and_nonfinite_duration(monkeypatch):
    run = AsyncMock(return_value=(0, b"x" * 3))
    monkeypatch.setattr(local_stt, "_run", run)
    assert asyncio.run(local_stt.decode(b"fixture")) is None
    run.reset_mock()
    assert asyncio.run(local_stt.decode(b"fixture", max_seconds=float("nan"))) is None
    run.assert_not_awaited()


def test_recognize_does_not_log_private_native_errors(ready, monkeypatch, caplog):
    monkeypatch.setattr(local_stt, "decode", AsyncMock(side_effect=RuntimeError(MARKER)))
    with caplog.at_level(logging.WARNING, logger="services.local_stt"):
        assert asyncio.run(local_stt.recognize(b"fixture")) is None
    assert caplog.records
    assert all(not r.exc_info and MARKER not in r.getMessage() for r in caplog.records)


def test_cancel_reaps_real_local_child(monkeypatch):
    async def scenario():
        started = asyncio.Event()
        seen = []
        spawn = asyncio.create_subprocess_exec
        async def capture(*args, **kwargs):
            proc = await spawn(*args, **kwargs)
            seen.append(proc)
            started.set()
            return proc
        monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
        task = asyncio.create_task(local_stt._run(
            [sys.executable, "-c", "import time; time.sleep(30)"], b"", 30))
        try:
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 4)
            assert seen[0].returncode is not None, "cancelled call leaked its local child"
        finally:
            for proc in seen:
                if proc.returncode is None:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), 3)
            if not task.done():
                task.cancel()
    asyncio.run(scenario())
