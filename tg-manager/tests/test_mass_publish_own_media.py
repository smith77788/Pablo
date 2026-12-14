"""Регрессия: в единую публикацию в каналы можно приложить СВОЁ медиа.

Жалоба владельца: «в публикации добавить медиа нельзя». На экране «Публикация в
наши каналы» можно было задать только ИИ-картинку по описанию (media_prompt) —
готовое фото/видео/файл владельца приложить было нечем. Теперь экран шлёт
`media_urls` (одна ссылка — одиночное вложение, несколько — альбом), ручка
проверяет их SSRF-гардом и кладёт в операцию, а исполнитель скачивает каждую
и публикует через `post_to_channel` (альбом — одной группой).

Проверяем всю цепочку:
* ручка кладёт media_urls в параметры операции;
* внутренний/не-https адрес отбивается 400 (SSRF), операция не ставится;
* своё медиа + описание ИИ-картинки вместе — 400 (у поста одно вложение);
* post_to_channel со списком из нескольких файлов шлёт их send_file ОДНОЙ
  группой (альбомом), а один файл — одиночным вложением;
* экран собирает media_urls из поля mpMedia и сбрасывает его.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from services import account_manager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── ручка /api/miniapp/mass_publish ─────────────────────────────────────────────

class _Pool:
    async def fetchval(self, *a, **k):
        return 3

    async def fetch(self, *a, **k):
        return []

    async def fetchrow(self, *a, **k):
        return None

    async def execute(self, *a, **k):
        return "OK"


def _post(monkeypatch, body):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, operation_bus

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 777)
    submitted: list[tuple[str, dict]] = []

    async def _submit(pool, uid, op_type, params, **k):
        submitted.append((op_type, params))
        return 1

    monkeypatch.setattr(operation_bus, "submit", _submit)

    async def _go():
        app = web.Application()
        mini_app_api.setup_routes(app, _Pool())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            r = await client.post("/api/miniapp/mass_publish", json=body)
            return r.status, submitted
        finally:
            await client.close()

    return asyncio.run(_go())


def test_own_media_urls_reach_the_operation(monkeypatch):
    status, sub = _post(monkeypatch, {
        "text": "пост",
        "media_urls": ["https://example.com/a.jpg", "https://cdn.example.org/b.mp4"],
    })
    assert status == 200 and len(sub) == 1, (status, sub)
    assert sub[0][1].get("media_urls") == [
        "https://example.com/a.jpg", "https://cdn.example.org/b.mp4"], sub


@pytest.mark.parametrize("bad", [
    "http://example.com/a.jpg",      # не https
    "https://127.0.0.1/a.jpg",       # внутренний литерал
    "https://localhost/a.jpg",       # localhost
    "https://169.254.169.254/x",     # метаданные облака
])
def test_internal_or_non_https_media_is_refused(monkeypatch, bad):
    status, sub = _post(monkeypatch, {"text": "пост", "media_urls": [bad]})
    assert status == 400 and sub == [], (bad, status, sub)


def test_own_media_and_ai_image_together_is_refused(monkeypatch):
    status, sub = _post(monkeypatch, {
        "text": "пост",
        "media_urls": ["https://example.com/a.jpg"],
        "media_prompt": "тёплая кофейня",
    })
    assert status == 400 and sub == [], (status, sub)


def test_more_than_ten_media_is_refused(monkeypatch):
    urls = [f"https://example.com/{i}.jpg" for i in range(11)]
    status, sub = _post(monkeypatch, {"text": "пост", "media_urls": urls})
    assert status == 400 and sub == [], (status, sub)


def test_absent_media_still_publishes(monkeypatch):
    # Контроль: публикация без своего медиа работает как раньше.
    status, sub = _post(monkeypatch, {"text": "пост"})
    assert status == 200 and len(sub) == 1
    assert "media_urls" not in sub[0][1]


# ── post_to_channel: альбом уходит одной группой ────────────────────────────────

class _Msg:
    id = 555


class _AlbumClient:
    def __init__(self):
        self.send_file_calls = []
        self.send_message_calls = []

    async def send_file(self, peer, file=None, caption=None, **kw):
        self.send_file_calls.append({"peer": peer, "file": file, "caption": caption})
        # Telethon на списке файлов возвращает список сообщений.
        if isinstance(file, (list, tuple)):
            return [_Msg() for _ in file]
        return _Msg()

    async def send_message(self, peer, text, **kw):
        self.send_message_calls.append((peer, text))
        return _Msg()


def _stub_client(monkeypatch, client):
    async def _connected(*a, **k):
        return None

    async def _disconnected(*a, **k):
        return None

    monkeypatch.setattr(account_manager, "_make_client", lambda *a: client)
    monkeypatch.setattr(account_manager, "_connect_and_track", _connected)
    monkeypatch.setattr(account_manager, "safe_disconnect", _disconnected)


def test_album_is_sent_as_one_group(monkeypatch):
    client = _AlbumClient()
    _stub_client(monkeypatch, client)
    items = [(b"aaa", "a.jpg"), (b"bbb", "b.jpg"), (b"ccc", "c.jpg")]
    res = asyncio.run(account_manager.post_to_channel(
        "session", "@target", "подпись", media_items=items))
    assert res.get("msg_id") == 555, res
    assert len(client.send_file_calls) == 1, "альбом должен уйти ОДНИМ вызовом"
    sent = client.send_file_calls[0]["file"]
    assert isinstance(sent, list) and len(sent) == 3, "три файла — одной группой"
    assert client.send_file_calls[0]["caption"] == "подпись"
    assert client.send_message_calls == [], "альбом не должен уходить текстом"


def test_single_item_is_a_plain_attachment(monkeypatch):
    client = _AlbumClient()
    _stub_client(monkeypatch, client)
    res = asyncio.run(account_manager.post_to_channel(
        "session", "@target", "подпись", media_items=[(b"aaa", "a.jpg")]))
    assert res.get("msg_id") == 555
    assert len(client.send_file_calls) == 1
    # Один файл — не список.
    assert not isinstance(client.send_file_calls[0]["file"], (list, tuple))


# ── экран: поле mpMedia и его проводка ──────────────────────────────────────────

def _index() -> str:
    with open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8") as f:
        return f.read()


def test_screen_has_own_media_field():
    html = _index()
    assert 'id="mpMedia"' in html, "нет поля своего медиа на экране публикации"
    assert "pickMediaAppend('mpMedia'" in html, "нет загрузки медиа с устройства"


def test_send_wires_media_urls():
    import re
    html = _index()
    m = re.search(r"async function sendMassPublish\(\)\s*\{(.*?)\n\}", html, re.DOTALL)
    assert m, "sendMassPublish не найдена"
    body = m.group(1)
    assert "mpMediaUrls()" in body, "текст не читает ссылки медиа"
    assert "payload.media_urls = _mediaUrls" in body, "media_urls не уходит в ручку"


def test_open_resets_media():
    import re
    html = _index()
    m = re.search(r"function openMassPub\(projectId, channelId\)\s*\{(.*?)\n\}", html, re.DOTALL)
    assert m and "mpMedia" in m.group(1), "openMassPub не сбрасывает поле медиа"
