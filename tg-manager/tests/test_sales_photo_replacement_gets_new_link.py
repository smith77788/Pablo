"""Замена фото товара: покупатель видит новое фото, а не то, что Telegram запомнил.

НАХОДКА (27.12.2026, при подготовке живой проверки новинок): карточка товара в
магазине показывает фото через превью ссылки /media/p/{id}/{подпись}. Адрес
зависел только от номера товара, а Telegram запоминает превью по адресу. После
«Заменить фото» покупатель мог видеть прежний снимок.

Теперь у снимка есть отпечаток (attributes.photo_v), и он входит в ссылку как
?v=…: другой снимок — другой адрес.
"""
from __future__ import annotations

import asyncio

from services import sales_photos as sp

KEY = "1234567890:synthetic-test-token-not-real"
BASE = "https://app.example.com"
JPEG_A = b"\xff\xd8\xff" + b"A" * 64
JPEG_B = b"\xff\xd8\xff" + b"B" * 64


class _Conn:
    def __init__(self, log):
        self.log = log

    def transaction(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def fetchval(self, sql, *args):
        self.log.append((sql, args))
        return args[0]

    async def execute(self, sql, *args):
        self.log.append((sql, args))


class _Pool:
    def __init__(self):
        self.log = []

    def acquire(self):
        return _Conn(self.log)


def _saved_attrs(data: bytes) -> dict:
    """attributes, которые save_upload пишет товару для этого снимка."""
    pool = _Pool()
    assert asyncio.run(sp.save_upload(pool, 42, 7, data)) == ""
    sql, args = pool.log[0]
    assert "'photo_v'" in sql, "отпечаток снимка не сохраняется вместе с фото"
    return {"photo": args[2], "photo_v": args[3]}


def test_после_замены_фото_ссылка_покупателя_другая(monkeypatch):
    monkeypatch.setattr(sp, "_secret", lambda: KEY.encode())
    first = sp.buyer_url({"id": 42, "attributes": _saved_attrs(JPEG_A)}, BASE)
    second = sp.buyer_url({"id": 42, "attributes": _saved_attrs(JPEG_B)}, BASE)
    assert first and second and first != second, "после замены фото адрес тот же: Telegram покажет старое превью"
    sig = sp.public_sig(42)
    assert first.startswith(f"{BASE}/media/p/42/{sig}?v=")
    # Тот же снимок — тот же адрес: превью не дёргается зря.
    assert first == sp.buyer_url({"id": 42, "attributes": _saved_attrs(JPEG_A)}, BASE)


def test_чужой_мусор_в_отпечатке_в_ссылку_не_попадает(monkeypatch):
    monkeypatch.setattr(sp, "_secret", lambda: KEY.encode())
    for bad in ("../../x", "ZZZZZZZZZZZZ", "abc", 123, None, "a" * 40):
        url = sp.buyer_url({"id": 42, "attributes": {"photo": sp.UPLOADED, "photo_v": bad}}, BASE)
        assert url == f"{BASE}/media/p/42/{sp.public_sig(42)}"


def test_ответ_загрузки_отдаёт_новую_ссылку():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / "services" / "mini_app_sales.py").read_text(encoding="utf-8")
    assert '"photo_v": sales_photos.version_of(data)' in src, "миниатюра у владельца берёт старый адрес из кэша"
