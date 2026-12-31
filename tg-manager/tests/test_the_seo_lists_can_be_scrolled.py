"""Листание трёх списков SEO: дверь, страница и кнопка — без базы.

Что страница читается теми же запросами, что и сводка (иначе вторая страница
была бы выборкой по другому условию), что выборка привязана к владельцу, что
неизвестный список отклоняется с причиной и что кнопка «Загрузить ещё» идёт
через общую дверь UI.more.

Замыслы 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def _growth() -> str:
    return (ROOT / "services" / "mini_app_growth.py").read_text("utf-8")


def test_dver_est_i_ona_tolko_na_chtenie():
    src = _growth()
    assert 'app.router.add_get("/api/miniapp/seo/list", seo_list)' in src
    assert 'add_post("/api/miniapp/seo/list"' not in src, (
        "листание ничего не меняет — POST здесь не нужен")


def test_stranica_privyazana_k_vladelcu():
    fn = api_function("seo_list")
    assert "uid = _get_uid(request)" in fn and 'return _err("Unauthorized", 401)' in fn
    assert "pool.fetch(sql, uid, limit, offset)" in fn, (
        "владелец обязан быть первым параметром запроса")
    spec = _growth().split("_SEO_LISTS = {")[1].split("\n    }")[0]
    assert spec.count("owner_id=$1") >= 3, "каждый список фильтруется по владельцу"
    assert spec.count("LIMIT $2 OFFSET $3") == 3


def test_zaprosy_te_zhe_chto_v_svodke():
    """Вторая страница обязана быть продолжением первой, а не другой
    выборкой: условие и сортировка совпадают со сводкой."""
    src = _growth()
    spec = src.split("_SEO_LISTS = {")[1].split("\n    }")[0]
    for tail in ("FROM seo_ai_suggestions s",
                 "FROM bot_seo_suggestions bs",
                 "FROM search_memory"):
        assert tail in spec
    assert spec.count("ORDER BY s.created_at DESC") == 1
    assert spec.count("ORDER BY bs.created_at DESC") == 1
    assert spec.count("ORDER BY search_count DESC") == 1


def test_neizvestnyi_spisok_nazvan_pryamo():
    fn = api_function("seo_list")
    assert 'Неизвестный список' in fn and "400" in fn, (
        "пустой ответ на опечатку в имени списка выглядит как «ничего нет»")


def test_potolok_stranicy_ogranichen():
    fn = api_function("seo_list")
    assert "_list_limit(request, 20, 200)" in fn, (
        "без верхней границы страницей можно вычерпать всю таблицу разом")
    assert "_page_meta(offset, limit, len(out), total)" in fn


def test_spiski_ne_zhivut_v_stranice_pervogo_otkrytiya():
    """Объявление верхнего уровня ленивой нарезке не поддаётся: описание
    списков — функция, состояние — window._SEO (бюджет первого открытия)."""
    js = (ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text("utf-8")
    assert "function _seoList(kind)" in js
    assert "const _SEO_LISTS" not in js and "let _SEO_ROWS" not in js


def test_knopka_idet_cherez_obshchuyu_dver():
    fn = js_function("seoRender")
    assert "UI.more(" in fn
    for name in ("seoMoreKeywords", "seoMoreSuggestions", "seoMoreBots"):
        assert js_function(name), f"{name} зовётся из разметки и обязан существовать"


def test_dogruzka_prosit_smeshchenie_po_pokazannomu():
    fn = js_function("seoMore")
    assert "const off = (st.rows[kind] || []).length" in fn, (
        "смещение берётся по уже показанному, иначе страницы перекроются")
    assert "'&offset=' + off" in fn
    assert "st.rows[kind] || []).concat(items)" in fn, (
        "страница дописывается, а не заменяет показанное")


def test_sboi_dogruzki_ne_vyglyadit_kak_konec_spiska():
    fn = js_function("seoMore")
    tail = fn.split("} catch(e) {")[1]
    assert "Не дочитал список" in tail and "errRu(e)" in tail
    assert "throw e" in tail, (
        "общий охранник кнопки обязан узнать о сбое, иначе кнопка молча "
        "останется выключенной")
