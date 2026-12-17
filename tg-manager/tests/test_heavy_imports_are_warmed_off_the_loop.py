"""Тяжёлые SDK ИИ грузятся заранее в потоке, а не первым запросом в цикле.

Прод 17.12.2026: цикл событий стоял 2,1 с на ленивом импорте ресурсов
anthropic; 16.12 — 2,3 с на распаковке ассета для brotli.
"""
import asyncio
import pathlib
import threading

from services import import_warmup, miniapp_brotli

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_warmup_runs_off_the_event_loop(monkeypatch):
    seen = []

    def _touch():
        seen.append(threading.current_thread() is threading.main_thread())

    monkeypatch.setattr(import_warmup, "_TARGETS", (("x", _touch),))
    asyncio.run(import_warmup.warm())
    assert seen == [False]


def test_a_missing_package_does_not_break_startup(monkeypatch):
    def _boom():
        raise ImportError("нет пакета")

    monkeypatch.setattr(import_warmup, "_TARGETS", (("x", _boom),))
    asyncio.run(import_warmup.warm())


def test_main_spawns_the_warmup():
    assert "import_warmup.warm()" in (ROOT / "main.py").read_text(encoding="utf-8")


def test_brotli_source_bytes_are_made_off_the_loop(monkeypatch):
    if miniapp_brotli._brotli is None:
        return
    seen = []

    def _make():
        seen.append(threading.current_thread() is threading.main_thread())
        return b"x" * 100

    async def _go():
        assert miniapp_brotli.get_or_schedule("t.js", 1, _make) is None
        await asyncio.gather(*list(miniapp_brotli._br_tasks))

    monkeypatch.setattr(miniapp_brotli, "_br_cache", {})
    asyncio.run(_go())
    assert seen == [False]
