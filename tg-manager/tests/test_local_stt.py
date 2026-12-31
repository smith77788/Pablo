"""Локальное распознавание речи (services/local_stt): процессы, границы, отказы.

Распознаватель подменён настоящим исполняемым файлом-заглушкой, поэтому
проверяется вся обвязка: запуск процесса, окружение без секретов, PCM в stdin,
JSON из stdout, таймаут и ошибки. Разбор ogg/opus проверяется на настоящей
записи (нужен PyAV), а весь путь до слов — только там, где собран сам tinyasr
(образ прода: Dockerfile гоняет tests/fixtures/stt при сборке).
"""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from services import local_stt

FIXTURE = Path(__file__).parent / "fixtures" / "stt" / "librivox_en.ogg"
SECRET = "SYNTHETIC_BOT_TOKEN_0730"


def _fake_home(tmp_path: Path, script: str) -> Path:
    home = tmp_path / "stt"
    (home / "bin").mkdir(parents=True)
    (home / "models").mkdir()
    for name in local_stt.MODEL_FILES:
        (home / "models" / name).write_bytes(b"x")
    exe = home / "bin" / "infragram-stt"
    exe.write_text(f"#!{sys.executable}\n" + script, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return home


ECHO = r'''
import json, os, sys
pcm = sys.stdin.buffer.read()
print(json.dumps({"text": "привет %d" % (len(pcm) // 4), "lang": "ru", "seconds": len(pcm) / 64000, "speech": bool(pcm),
                  "argv": sys.argv[1:], "env": sorted(os.environ)}))
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, ECHO)
    monkeypatch.setattr(local_stt, "HOME", home)
    monkeypatch.setattr(local_stt, "_gate", None)
    monkeypatch.setenv("BOT_TOKEN", SECRET)
    return home


def test_нет_бинаря_или_модели_значит_нет_распознавания(tmp_path, monkeypatch):
    monkeypatch.setattr(local_stt, "HOME", tmp_path / "missing")
    assert local_stt.available() is False
    home = _fake_home(tmp_path, ECHO)
    monkeypatch.setattr(local_stt, "HOME", home)
    assert local_stt.available() is True
    (home / "models" / "tinylid.bin").unlink()
    assert local_stt.available() is False, "без модели языка распознавание не объявляется готовым"


async def test_без_распознавателя_ничего_не_запускается(tmp_path, monkeypatch):
    monkeypatch.setattr(local_stt, "HOME", tmp_path / "missing")

    async def boom(*a, **k):
        raise AssertionError("процесс не должен запускаться")

    monkeypatch.setattr(local_stt, "_run", boom)
    assert await local_stt.recognize(b"ogg") is None
    assert await local_stt.recognize_pcm(b"\0" * 8) is None


async def test_pcm_уходит_в_процесс_без_секретов_и_возвращается_текстом(fake):
    heard = await local_stt.recognize_pcm(b"\0\0\0\0" * 16000)
    assert heard is not None and heard.text == "привет 16000" and heard.lang == "ru"
    assert heard.seconds == pytest.approx(1.0)


async def test_окружение_распознавателя_пустое(fake, tmp_path):
    exe = fake / "bin" / "infragram-stt"
    code, out = await local_stt._run([str(exe)], b"", 20)
    answer = json.loads(out)
    assert code == 0
    assert "BOT_TOKEN" not in answer["env"], "токен бота не должен доходить до распознавателя"
    assert set(answer["env"]) <= {"PATH", "LANG", "HOME", "LC_CTYPE", "PWD", "SHLVL", "_"}


async def test_аргументы_распознавателя(fake):
    exe = fake / "bin" / "infragram-stt"
    seen = []

    async def run(argv, data, timeout):
        seen.append(argv)
        return 0, b'{"text": "ok", "lang": "ru", "speech": true, "seconds": 0.0}'

    old = local_stt._run
    local_stt._run = run
    try:
        assert await local_stt.recognize_pcm(b"\0" * 8) is not None
    finally:
        local_stt._run = old
    assert seen[0][0] == str(exe)
    assert seen[0][1:5] == ["--models", str(fake / "models"), "--langs", local_stt.LANGS]


@pytest.mark.parametrize("script", [
    "import sys; print('{\"error\": \"модель\"}'); sys.exit(2)",
    "print('не json')",
    "import sys; sys.exit(9)",
])
async def test_сбой_распознавателя_не_выходит_исключением(tmp_path, monkeypatch, script):
    monkeypatch.setattr(local_stt, "HOME", _fake_home(tmp_path, script))
    monkeypatch.setattr(local_stt, "_gate", None)
    assert await local_stt.recognize_pcm(b"\0" * 8) is None


async def test_зависший_распознаватель_снимается_по_таймауту(tmp_path, monkeypatch):
    import asyncio
    monkeypatch.setattr(local_stt, "HOME", _fake_home(tmp_path, "import time; time.sleep(30)"))
    monkeypatch.setattr(local_stt, "_gate", None)
    with pytest.raises(asyncio.TimeoutError):
        await local_stt.recognize_pcm(b"\0" * 8, timeout=0.5)


async def test_весь_путь_с_заглушкой_и_пустой_тишиной(fake, monkeypatch):
    async def decode(data, *, max_seconds=local_stt.MAX_SECONDS, timeout=30.0):
        return b""

    monkeypatch.setattr(local_stt, "decode", decode)
    assert await local_stt.recognize(b"ogg") is None, "нечего распознавать — нет и текста"


async def test_слишком_большой_файл_не_разбирается(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("не запускать декодер")

    monkeypatch.setattr(local_stt, "_run", boom)
    assert await local_stt.decode(b"x" * (local_stt.MAX_BYTES + 1)) is None
    assert await local_stt.decode(b"") is None


def test_декодер_не_тянет_проект_и_сеть():
    src = (Path(local_stt.__file__).with_name("stt_decode.py")).read_text(encoding="utf-8")
    imports = {line.split()[1] for line in src.splitlines()
               if line.startswith(("import ", "from ")) or line.strip().startswith("import ")}
    assert imports <= {"__future__", "io", "sys", "av"}, imports


async def test_ogg_opus_разбирается_в_pcm_16к():
    pytest.importorskip("av")
    pcm = await local_stt.decode(FIXTURE.read_bytes())
    assert pcm is not None and len(pcm) % 4 == 0
    assert 6.5 < len(pcm) / 4 / 16000 < 7.5, "запись 7 секунд"


async def test_чужой_формат_и_мусор_не_разбираются():
    pytest.importorskip("av")
    assert await local_stt.decode(b"\x89PNG\r\n\x1a\n" + b"\0" * 64) is None
    assert await local_stt.decode(os.urandom(4096)) is None


async def test_длинная_запись_отбрасывается():
    pytest.importorskip("av")
    assert await local_stt.decode(FIXTURE.read_bytes(), max_seconds=2) is None


@pytest.mark.skipif(not local_stt.available(), reason="tinyasr не собран в этой среде (есть в образе прода)")
async def test_настоящий_tinyasr_слышит_запись():
    pytest.importorskip("av")
    said = await local_stt.recognize(FIXTURE.read_bytes())
    assert said and "dashwood" in said.lower()
    check = await local_stt.self_check()
    assert check.get("ok") and "ru" in check.get("langs", [])
