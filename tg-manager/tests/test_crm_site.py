"""Сайт из CRM (Р9): страница из каталога, публикует владелец."""
from pathlib import Path

from services import crm_site as cs


def _d(**kw):
    d = {"company_name": "Свечная <лавка>", "company_about": "Делаем свечи\nвручную", "city": "Киев",
         "contact_url": "https://t.me/shop_bot?start=site",
         "products": [{"name": "Свеча <b>", "description": "x" * 300, "price_cents": 15000, "currency": "UAH",
                       "in_stock": True},
                      {"name": "Мыло", "description": "", "price_cents": 0, "currency": "UAH", "in_stock": False}]}
    d.update(kw)
    return d


def test_render_escapes_and_has_no_scripts():
    page = cs.render(_d())
    assert "<script" not in page.lower()
    assert "Свечная &lt;лавка&gt;" in page and "Свеча &lt;b&gt;" in page
    assert "150 UAH" in page and "Нет в наличии" in page and "…" in page
    assert 'href="https://t.me/shop_bot?start=site"' in page and "Киев" in page


def test_render_without_contact_or_products():
    page = cs.render(_d(contact_url=None, products=[]))
    assert "Написать в Telegram" not in page and 'class="grid"' not in page


def test_contact_url_and_slug():
    assert cs.contact_url("@shop_bot") == "https://t.me/shop_bot?start=site"
    assert cs.contact_url("bad name") is None
    s = cs.new_slug()
    assert cs._SLUG.match(s) and s != cs.new_slug()
    assert cs.page_url("https://x.example/", "abc123") == "https://x.example/p/abc123"


def test_preview():
    assert "бот-продавец" in cs.preview(None, None, False)
    t = cs.preview(_d(), "https://x.example/p/abc123", True)
    assert "Товаров на странице: 2" in t and "Опубликовано: https://x.example/p/abc123" in t
    assert "без данных клиентов" in cs.preview(_d(), None, False)


def test_sql_and_wiring():
    assert "WHERE slug = $1 AND published" in cs._BY_SLUG_SQL
    assert "owner_id = $1" in cs._PRODUCTS_SQL and "is_active" in cs._PRODUCTS_SQL
    root = Path(cs.__file__).parents[1]
    assert "crm_site.setup_routes" in (root / "services/mini_app_links.py").read_text()
    src = (root / "bot/handlers/crm_plan.py").read_text()
    assert 'Command("site")' in src and '"crmsite:on"' in src
    assert "crm_sites" in (root / "schema_v536_crm_sites.sql").read_text()


def test_empty_catalog_and_link_preview_meta():
    page = cs.render(_d(products=[]))
    assert "Каталог скоро появится. Напишите нам в Telegram" in page
    assert '<meta property="og:title" content="Свечная &lt;лавка&gt;">' in page
    assert 'og:description' in page
    assert "og:description" not in cs.render(_d(company_about=""))
    t = cs.preview(_d(products=[], company_about=""), None, False)
    assert "пока нет товаров" in t and "Не заполнено в профиле бота-продавца: описание" in t


def test_mobile_viewport():
    page = cs.render(_d())
    assert 'name="viewport" content="width=device-width,initial-scale=1"' in page
    assert "minmax(220px,1fr)" in page


# ── Витрина под каждого (Д2) ────────────────────────────────────────────────
_CID = "0b7c1f2e-3a4d-4e5f-8a9b-0c1d2e3f4a5b"


def test_showcase_link_is_signed(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:" + "A" * 30)
    param = cs.showcase_param("abc123", _CID)
    assert param.startswith(_CID + ".")
    assert cs.parse_showcase("abc123", param) == _CID
    assert cs.parse_showcase("other1", param) is None              # чужая страница
    assert cs.parse_showcase("abc123", _CID + ".0000000000000000") is None
    assert cs.parse_showcase("abc123", "x") is None and cs.parse_showcase("abc123", None) is None


def test_showcase_off_without_server_key(monkeypatch):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.delenv("MANAGER_BOT_TOKEN", raising=False)
    assert cs.showcase_param("abc123", _CID) is None


def test_personal_puts_what_they_took_first():
    prods = [{"name": "Свеча"}, {"name": "Мыло "}, {"name": "Крем"}]
    out = cs.personal(prods, {"мыло"})
    assert [p["name"] for p in out] == ["Мыло ", "Свеча", "Крем"] and out[0]["took"] and not out[1]["took"]


def test_personal_page_marks_and_hides_from_search():
    d = _d(personal=True, products=[{"name": "Мыло", "price_cents": 100, "currency": "UAH", "took": True}])
    page = cs.render(d)
    assert "Вы уже брали" in page and "Подборка для вас" in page and 'content="noindex"' in page
    plain = cs.render(_d())
    assert "Вы уже брали" not in plain and "noindex" not in plain


def test_showcase_wired_into_card_and_route():
    root = Path(__file__).resolve().parents[1]
    assert "_showcase(pool, uid, cid)" in (root / "services" / "crm_card.py").read_text(encoding="utf-8")
    src = (root / "services" / "crm_site.py").read_text(encoding="utf-8")
    assert 'parse_showcase(slug, request.query.get("for"))' in src and '"private, no-store"' in src
    js = (root / "mini_app" / "screens" / "crm_clients.js").read_text(encoding="utf-8")
    assert "Скопировать витрину для клиента" in js
