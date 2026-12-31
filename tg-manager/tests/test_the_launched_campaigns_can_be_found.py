"""Запущенную кампанию можно найти снова.

РАЗРЫВ. Кампанию по нескольким ресурсам запускал `launch_campaign`, посмотреть
ОДНУ можно было по идентификатору (`/api/miniapp/campaign/{id}`), а списка
своих кампаний не было ни одного маршрута: `broadcast_campaigns` мини-апп не
читал вовсе. Идентификатор жил в памяти экрана — закрытое приложение уносило
волну навсегда: ни истории, ни отчёта, ни повода вернуться. Экран «Кампании в
ЛС» показывает другую таблицу (`dm_campaigns`) и к этим волнам отношения не
имеет.

Замыслы 5, 6 и 7 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import campaign_hub as ch
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_vyborka_tolko_svoikh_i_so_stranitsei():
    sql = ch._LIST_SQL
    assert "c.owner_id = $1" in sql, "чужие кампании нас не касаются"
    assert "LIMIT $2 OFFSET $3" in sql
    assert "ORDER BY c.created_at DESC" in sql


def test_progress_schitaetsya_odnim_zaprosom():
    """Сто кампаний не должны превращаться в сто запросов (N+1)."""
    sql = ch._LIST_SQL
    assert "LEFT JOIN broadcast_campaign_ops" in sql
    assert "LEFT JOIN operation_queue" in sql
    assert "GROUP BY c.id" in sql
    body = (ROOT / "services" / "campaign_hub.py").read_text("utf-8").split(
        "async def list_campaigns")[1]
    assert "for r in rows" in body and "await pool.fetch(_LIST_SQL" in body
    assert body.count("await pool.") == 2, (
        "запрос на строку внутри списка — это N+1")


def test_kampaniya_bez_operatsii_ne_vydaetsya_za_rabotayushchuyu():
    words = ch.campaign_words({"status": "failed", "ops": 0})
    assert words == "не запустилась; ни одной операции не поставлено"


def test_sorvavshiesya_operatsii_nazvany():
    words = ch.campaign_words({"status": "running", "ops": 4, "done": 10,
                               "total": 40, "failed": 2})
    assert words == "идёт; сделано 10 из 40, операций 4, сорвалось операций: 2"


def test_statusy_po_russki():
    assert set(ch.STATUS_RU) >= {"running", "partial", "failed", "done"}
    assert all(not v.isascii() for v in ch.STATUS_RU.values()), (
        "владелец не понимает английских кодов статуса"
    )


def test_ruchka_schitaet_stranitsu_i_prosit_vkhod():
    fn = api_function("campaigns_launched")
    assert "Unauthorized" in fn
    assert "_list_limit(request, 20, 100)" in fn and "_list_offset(request)" in fn
    assert "_page_meta(" in fn, "список без итога снова соврёт о размере"
    assert "Не удалось прочитать список кампаний." in fn


def test_razdel_imeet_mesto_i_ego_zovut():
    scr = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "box.id = 'waveList'" in scr, "разделу нужно своё место"
    ch_scr = (ROOT / "mini_app" / "screens" / "app_channels.js").read_text("utf-8")
    assert "loadLaunchedCampaigns()" in ch_scr, (
        "раздел, который никто не зовёт, владелец не увидит")


def test_pustoi_spisok_govorit_chto_on_znachit():
    fn = js_function("_wavePaint")
    assert "Таких кампаний ещё не было" in fn
    assert "UI.more(" in fn, "список обязан называть свой настоящий размер"
    assert "openCampaignProgress(" in fn, "у строки должна быть дверь внутрь"


def test_kartochka_pokazyvaet_resursy_i_vedet_v_operatsii():
    fn = js_function("openCampaignProgress")
    assert "Личные сообщения" in fn and "Каналы" in fn
    assert "Операций по кампании ещё нет." in fn
    assert "openOps()" in fn, "от кампании должна быть дорога к её операциям"


def test_marshrut_zaregistrirovan_i_ne_pereekhal():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/campaigns/launched" in snap
    src = (ROOT / "services" / "mini_app_broadcast.py").read_text("utf-8")
    i = src.index('add_get("/api/miniapp/campaigns/launched"')
    j = src.index('add_get("/api/miniapp/campaign/{campaign_id}"')
    assert i < j, (
        "статический адрес обязан стоять раньше шаблона с идентификатором, "
        "иначе список уйдёт в карточку")
