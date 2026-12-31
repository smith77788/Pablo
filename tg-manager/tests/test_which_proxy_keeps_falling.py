"""Видно, какой ИМЕННО прокси падает, а не только сколько простоя всего.

РАЗРЫВ. Сводка выживаемости считала простой флота из-за прокси одним числом
(«7 падений, 2 идут сейчас, 134 аккаунто-часа»), а экран прокси показывал
только «жив/мёртв СЕЙЧАС»: прокси, падавший шесть раз за месяц и поднявшийся к
утру, выглядел там здоровым. Действие у владельца при этом ровно одно —
заменить ТОТ САМЫЙ прокси, и он не знал какой.

Замыслы 1, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def _sql() -> str:
    src = (ROOT / "services" / "account_survival.py").read_text("utf-8")
    return src.split("_BY_PROXY_SQL = ")[1].split('"""', 2)[1]


def test_vyborka_tolko_svoikh_proksi_i_za_period():
    sql = _sql()
    assert "o.owner_id = $1" in sql
    assert "up.owner_id = o.owner_id" in sql, (
        "джойн к парку без владельца подтянул бы чужую метку прокси")
    assert "make_interval(days => $2)" in sql and "LIMIT $3" in sql


def test_chasy_prostoya_schitayutsya_akkaunt_na_chas():
    sql = _sql()
    assert "o.accounts * EXTRACT(EPOCH FROM (" in sql, (
        "простой измеряется в аккаунто-часах: стоял не прокси, а аккаунты")
    assert "GREATEST(o.started_at, now() - make_interval(days => $2))" in sql, (
        "падение, начавшееся до окна, обязано считаться только внутри окна")


def test_sortirovka_vedet_k_glavnomu_vinovniku():
    sql = _sql()
    assert "ORDER BY account_hours DESC, outages DESC" in sql


def test_adres_proksi_ne_uhodit_shifrotekstom():
    fn = api_function("proxy_outages_route")
    assert 'raw = r.pop("proxy_url", "")' in fn, (
        "сырую строку из БД отдавать наружу нельзя")
    assert "mask_proxy_url(decrypt_token(raw))" in fn
    assert "mask_proxy_url(raw)" in fn, (
        "не расшифровалось — всё равно маскируем, а не показываем как есть")


def test_period_zazhat_i_dver_tolko_na_chtenie():
    src = (ROOT / "services" / "mini_app_proxies.py").read_text("utf-8")
    assert ('app.router.add_get("/api/miniapp/proxy_outages", proxy_outages_route)'
            in src)
    assert 'add_post("/api/miniapp/proxy_outages"' not in src
    fn = api_function("proxy_outages_route")
    assert "max(1, min(90, int(" in fn
    assert "not uid" in fn and '_err("Unauthorized", 401)' in fn


def test_udalennyi_iz_parka_proksi_nazvan():
    """Падения остаются в журнале и после удаления прокси. Строка без метки
    выглядела бы как безымянная ошибка."""
    src = (ROOT / "services" / "account_survival.py").read_text("utf-8")
    fn = src.split("async def proxy_downtime_by_proxy(")[1].split("\nasync def ")[0]
    assert '"gone": r["proxy_url"] is None' in fn
    assert "🗑 удалён из парка" in js_function("loadProxyOutages")


def test_pustoi_zhurnal_ne_vydaetsya_za_ideal():
    fn = js_function("loadProxyOutages")
    flat = " ".join(fn.replace("'\n        + '", "").split())
    assert "Это не «прокси идеальны»" in flat


def test_blok_est_na_ekrane_i_zovetsya():
    js = (ROOT / "mini_app" / "screens" / "app_links_proxies.js").read_text("utf-8")
    assert "loadProxyOutages();" in js, "блок без вызова не появится"
    assert '<div id="proxyOutages"' in js
    assert '<div id="proxyOutages"' not in (
        ROOT / "mini_app" / "index.html").read_text("utf-8"), (
        "index.html только худеет — разметка живёт в модуле")
    fn = js_function("loadProxyOutages")
    assert "UI.segmented(" in fn and "'loadProxyOutages'" in fn, (
        "смена периода обязана перечитывать данные с сервера")
