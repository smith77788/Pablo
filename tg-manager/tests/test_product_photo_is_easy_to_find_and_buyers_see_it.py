"""Фото товара в «Продажах»: где добавить — видно сразу, и покупатель его видит.

ЖАЛОБА ВЛАДЕЛЬЦА (26.12.2026): «Я до сих пор не вижу в Продажах, где добавить
фото товара». Загрузка была, но только в карточке товара, куда попадали нажатием
на название; в форме «название, цена…» и в прайсе её не было. А загруженный файл
покупатель в магазине не видел вовсе: витрина показывала только фото из поста
канала.

Теперь: поле фото в форме товара, кнопка 📷 и миниатюра в каждой строке прайса,
кнопка «Убрать фото» в карточке. Загруженный файл отдаётся покупателю по
подписанной ссылке /media/p/{id}/{подпись}, и карточка товара в магазине
показывает фото владельца раньше фото из поста.
"""
from __future__ import annotations

import pathlib

from services import sales_photos as sp

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
KEY = "1234567890:synthetic-test-token-not-real"
BASE = "https://app.example.com"


def _uploaded(pid=42):
    return {"id": pid, "attributes": {"photo": sp.UPLOADED}}


def test_форма_товара_и_прайс_показывают_где_добавить_фото():
    assert 'id="np_photo"' in JS, "в форме товара нет поля фото"
    assert "📷 Фото товара" in JS
    assert "spRowPhoto(" in JS and "Добавить фото товара" in JS, "в строке прайса нет кнопки 📷"
    assert "pr.photo_url" in JS, "прайс не показывает миниатюру"
    assert "spPhotoRemove(" in JS, "фото нельзя убрать"
    # Новый товар с фото: фото уходит после создания, по id из ответа сервера.
    assert "r.product && r.product.id" in JS and "_spUploadPhoto(prid, photo)" in JS


def test_загруженное_фото_получает_подписанную_ссылку(monkeypatch):
    monkeypatch.setattr(sp, "_secret", lambda: KEY.encode())
    url = sp.buyer_url(_uploaded(), BASE)
    sig = sp.public_sig(42)
    assert url == f"{BASE}/media/p/42/{sig}" and len(sig) == sp.SIG_LEN
    assert sp.sig_ok(42, sig)
    # Подпись другого товара не подходит: адреса не перебрать по номерам.
    assert not sp.sig_ok(43, sig) and not sp.sig_ok(42, "0" * sp.SIG_LEN) and not sp.sig_ok(42, None)


def test_без_ключа_или_адреса_сервера_ссылки_нет(monkeypatch):
    monkeypatch.setattr(sp, "_secret", lambda: b"")
    assert sp.public_sig(42) == "" and not sp.sig_ok(42, "")
    assert sp.buyer_url(_uploaded(), BASE) == ""
    monkeypatch.setattr(sp, "_secret", lambda: KEY.encode())
    assert sp.buyer_url(_uploaded(), "http://insecure.example.com") == ""
    assert sp.buyer_url(_uploaded(), "") == ""


def test_ссылка_владельца_отдаётся_как_есть_без_фото_пусто(monkeypatch):
    monkeypatch.setattr(sp, "_secret", lambda: KEY.encode())
    link = {"id": 5, "attributes": {"photo": "https://cdn.example.com/p.jpg"}}
    assert sp.buyer_url(link, BASE) == "https://cdn.example.com/p.jpg"
    assert sp.buyer_url({"id": 5, "attributes": {}}, BASE) == ""
    assert sp.buyer_url({"id": 5, "attributes": {"photo": ""}}, BASE) == ""


def test_витрина_магазина_показывает_фото_владельца_первым(monkeypatch):
    from services import sales_shop
    monkeypatch.setattr(sp, "_secret", lambda: KEY.encode())
    monkeypatch.setattr(sp, "server_base", lambda: BASE)
    assert sales_shop._photo(_uploaded(7)) == f"{BASE}/media/p/7/{sp.public_sig(7)}"
    assert sales_shop._photo({"id": 7, "attributes": {"post": "chan/5"}}) == ""
    handler = (ROOT / "bot" / "handlers" / "sales_shop.py").read_text(encoding="utf-8")
    assert 'p.get("photo") or' in handler, "карточка в магазине не берёт фото владельца"


def test_публичная_ручка_фото_зарегистрирована():
    src = (ROOT / "services" / "mini_app_sales.py").read_text(encoding="utf-8")
    assert 'add_get("/media/p/{prid}/{sig}", sales_photo_public)' in src
    assert '"photo_url": sales_photos.buyer_url(' in src and "_with_photo_urls(" in src


def test_выбор_фото_записан_в_геноме():
    """Исчезни выбор фото из формы или карточки — сторож генома это назовёт."""
    import json
    rec = json.loads((ROOT / "functional_genome.json").read_text(encoding="utf-8"))["features"]
    for cid in ("control:np_photo", "control:pc_photo_file"):
        assert rec[cid]["control"] == "input:file", cid
    assert rec["control:np_photo"]["depth"] <= 2
