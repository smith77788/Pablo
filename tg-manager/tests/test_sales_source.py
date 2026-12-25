"""Запуск точки по готовому ресурсу (services/sales_source.py)."""
import pytest

from services import sales_source as ss


def test_ссылки_на_канал_и_сайт():
    assert ss.normalize("@coffee_zerno") == "https://t.me/s/coffee_zerno"
    assert ss.normalize("https://t.me/coffee_zerno") == "https://t.me/s/coffee_zerno"
    assert ss.normalize("t.me/s/coffee_zerno/") == "https://t.me/s/coffee_zerno"
    assert ss.normalize("zerno.ua/menu") == "https://zerno.ua/menu"
    for bad in ("http://zerno.ua", "ftp://x", "", "javascript:alert(1)"):
        with pytest.raises(ss.SourceError):
            ss.normalize(bad)


def test_текст_страницы_без_скриптов():
    html = ("<html><head><title>x</title></head><body><script>var a=1</script>"
            "<h1>Кофейня</h1><p>Капучино &mdash; 70 грн</p><style>p{}</style><div>Доставка 30 минут</div></body>")
    t = ss.page_text(html, "https://zerno.ua")
    assert "Кофейня" in t and "Капучино — 70 грн" in t and "Доставка" in t
    assert "var a" not in t and "p{}" not in t


def test_текст_канала_только_посты():
    html = ('<div class="tgme_header">Шапка</div>'
            '<div class="tgme_widget_message_text js-message_text" dir="auto">Новинка: раф <b>90</b></div>'
            '<div class="tgme_widget_message_text" dir="auto">Работаем до 22</div>')
    t = ss.page_text(html, "https://t.me/s/zerno")
    assert t.splitlines()[0].startswith("Новинка: раф") and "Работаем до 22" in t and "Шапка" not in t


def test_выгрузка_переписки():
    assert ss.chat_export({"messages": []}) and ss.chat_export({"chats": {"list": []}})
    assert not ss.chat_export({"text": "x"}) and not ss.chat_export([1])


def test_страница_отдаётся_вместе_с_конечным_адресом(monkeypatch):
    """get() — пара (HTML, адрес после переадресации), fetch_html() — только HTML."""
    import asyncio

    import aiohttp

    from services import sales_source, security

    class _Resp:
        def __init__(self, status, headers, body=b""):
            self.status, self.headers, self.charset, self.content = status, headers, "utf-8", self
            self._body = body

        async def read(self, _n):
            return self._body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    class _Session:
        def __init__(self, **_kw):
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        def get(self, url, **_kw):
            if url.endswith("/old"):
                return _Resp(302, {"Location": "/new"})
            return _Resp(200, {"Content-Type": "text/html"}, "<p>Прайс</p>".encode())

    async def _public(_url):
        return True

    monkeypatch.setattr(security, "resolve_url_is_public", _public)
    monkeypatch.setattr(aiohttp, "ClientSession", _Session)
    pair = asyncio.run(sales_source.get("https://shop.example/old"))
    assert pair == ("<p>Прайс</p>", "https://shop.example/new")
    assert asyncio.run(sales_source.fetch_html("https://shop.example/old")) == "<p>Прайс</p>"
