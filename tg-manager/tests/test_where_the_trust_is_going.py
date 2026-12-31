"""Видно, у кого ПАДАЕТ доверие, а не только сегодняшнее число.

РАЗРЫВ. `account_trust_history` писался каждые полчаса с самого начала и
чистился по сроку — а читать его не читал НИКТО. Экран показывал только
сегодняшний процент: аккаунт, у которого доверие сползает третью неделю, и
аккаунт, который только что поднялся с нуля, выглядели одинаково, хотя делать
с ними надо противоположное.

Замыслы 1, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import trust_engine as te
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def _sql() -> str:
    src = (ROOT / "services" / "trust_engine.py").read_text("utf-8")
    return src.split("_FALLING_SQL = ")[1].split('"""', 2)[1]


def test_procenty_nazvany_s_napravleniem():
    w = te.trend_words({"first_score": 0.95, "last_score": 0.62})
    assert w == "доверие упало с 95% до 62%", w


def test_vyborka_tolko_svoya_i_za_period():
    sql = _sql()
    assert "owner_id = $1" in sql
    assert "a.owner_id = $1" in sql, (
        "джойн к аккаунтам без владельца показал бы чужое имя")
    assert "make_interval(days => $2)" in sql and "LIMIT $4" in sql


def test_odna_tochka_tendenciei_ne_schitaetsya():
    sql = _sql()
    assert "h.points >= 2" in sql, (
        "по одному замеру падения не бывает — это первая запись, а не падение")
    assert "(h.first_score - h.last_score) >= $3" in sql, (
        "мелкое колебание расчёта за тенденцию не выдаём")


def test_porog_padeniya_est_i_nazvan_na_ekrane():
    assert te.MIN_DROP > 0
    fn = js_function("loadTrustTrend")
    assert "num(d.min_drop)" in fn, (
        "«падений нет» без порога читается как «доверие у всех ровное»")


def test_dver_zakryta_vladelcem_i_tolko_na_chtenie():
    src = (ROOT / "services" / "mini_app_accounts.py").read_text("utf-8")
    assert ('app.router.add_get("/api/miniapp/accounts/trust_trend", '
            'accounts_trust_trend)' in src)
    assert 'add_post("/api/miniapp/accounts/trust_trend"' not in src
    fn = api_function("accounts_trust_trend")
    assert "not uid" in fn and '_err("Unauthorized", 401)' in fn
    assert "max(1, min(180, int(" in fn


def test_korotkaya_istoriya_nazvana_pryamo():
    """Замер хранится ограниченный срок: «за 180 дней падений нет» может
    значить «истории за 180 дней нет»."""
    src = (ROOT / "services" / "trust_engine.py").read_text("utf-8")
    fn = src.split("async def falling(")[1].split("\nasync def ")[0]
    flat = " ".join(fn.replace('"\n                 "', "").split())
    assert "за дальний период истории может просто не быть" in flat


def test_blok_est_na_ekrane_i_ne_lezet_v_monolit():
    js = (ROOT / "mini_app" / "screens" / "infra.js").read_text("utf-8")
    assert "loadTrustTrend();" in js, "блок без вызова не появится"
    assert "box.id = 'ihTrust'" in js
    assert "ihTrust" not in (ROOT / "mini_app" / "index.html").read_text("utf-8")
    fn = js_function("loadTrustTrend")
    assert "openAccount(" in fn, "из строки обязан быть путь в карточку аккаунта"


def test_sboi_chteniya_ne_chitaetsya_kak_rovnoe_doverie():
    fn = js_function("loadTrustTrend")
    tail = fn.split("} catch(e) {")[1]
    assert "История доверия не прочиталась" in tail
