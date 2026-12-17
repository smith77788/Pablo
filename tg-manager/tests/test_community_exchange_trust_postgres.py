"""Биржа ресурсов и протокол доверия на ЖИВОЙ базе.

Доказываем:
  1. Заказ — только по опубликованному предложению или услуге; не у себя;
     двойной /order по одному предложению не плодит второй открытый заказ.
  2. Переходы проверяют роль и исходный статус в одном UPDATE: покупатель
     не примет заказ за исполнителя, устаревшая кнопка ничего не меняет,
     полный цикл пишет историю, завершение даёт связь «сотрудничал».
  3. Отзыв — только стороне завершённого заказа, звёзды один раз; спор
     решает администрация ровно один раз, решение уходит в историю.
  4. Уведомление о событии занимается до отправки — второй раз не уходит.
  5. Доверие: три слоя раздельно; подтверждение личности ставит ✅, отзыв
     подтверждения снимает; проигранный спор снижает оценку с объяснением;
     профиль «только администрации» скрыт от участника.
  6. Запрос без ответа истекает с записью в историю.
"""
from __future__ import annotations

import pytest

from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    _run, community, pool,
)

BUYER, SELLER, OTHER = 701, 702, 703


def _members(pool, cid):
    from services import community_society as soc
    for tg, name in ((BUYER, "Борис"), (SELLER, "Света"), (OTHER, "Олег")):
        _run(soc.touch_member(pool, cid, tg, username=f"u{tg}", full_name=name, joined=True))


def _published_offer(pool, cid, kind="offer", price=None):
    from services import community_society as soc
    body, p, cat = soc.listing_meta("Настройка рекламы под ключ\nЦена: 15 000\nКатегория: Трафик")
    lst = _run(soc.create_listing(pool, cid, kind, title="Запуск рекламы", body=body, author_user_id=SELLER,
                                  author_name="Света", price=price if price is not None else p, category=cat))
    _run(pool.execute("UPDATE cb_listings SET status='published' WHERE id=$1", lst["id"]))
    return lst


def test_listing_meta_and_order_creation_rules(pool, community):
    from services import community_exchange as ex
    cid = community["id"]
    _members(pool, cid)
    lst = _published_offer(pool, cid)
    assert lst["price"] == 15000.0 and lst["category"] == "Трафик" and "Цена" not in lst["body"]
    o = _run(ex.create_order(pool, cid, buyer_tg=BUYER, listing_id=lst["id"], details="нужно к пятнице"))
    assert o["seller_tg"] == SELLER and o["status"] == "requested" and o["price"] == 15000.0 and o["event_id"]
    with pytest.raises(ValueError, match="незакрытый заказ"):
        _run(ex.create_order(pool, cid, buyer_tg=BUYER, listing_id=lst["id"]))
    with pytest.raises(ValueError, match="самого себя"):
        _run(ex.create_order(pool, cid, buyer_tg=SELLER, listing_id=lst["id"]))
    req = _published_offer(pool, cid, kind="request")
    with pytest.raises(ValueError, match="предложение или услугу"):
        _run(ex.create_order(pool, cid, buyer_tg=BUYER, listing_id=req["id"]))
    _run(pool.execute("UPDATE cb_listings SET status='closed' WHERE id=$1", lst["id"]))
    with pytest.raises(ValueError, match="не опубликовано"):
        _run(ex.create_order(pool, cid, buyer_tg=OTHER, listing_id=lst["id"]))
    # Прямой заказ участнику без предложения.
    d = _run(ex.create_order(pool, cid, buyer_tg=OTHER, seller_tg=SELLER, title="Аудит кабинета", price="3 000"))
    assert d["price"] == 3000.0 and d["listing_id"] is None


def test_full_lifecycle_roles_history_and_graph(pool, community):
    from services import community_exchange as ex
    from services import community_graph as cg
    cid = community["id"]
    _members(pool, cid)
    _run(cg.sync_community(pool, cid))
    o = _run(ex.create_order(pool, cid, buyer_tg=BUYER, listing_id=_published_offer(pool, cid)["id"]))
    with pytest.raises(ValueError, match="недоступно"):
        _run(ex.transition(pool, o["id"], actor_tg=BUYER, action="accept"))
    with pytest.raises(ValueError, match="недоступно"):
        _run(ex.transition(pool, o["id"], actor_tg=OTHER, action="cancel"))
    a = _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="accept"))
    assert a["status"] == "accepted" and a["actor_role"] == "seller"
    with pytest.raises(ValueError, match="недоступно"):   # повтор той же кнопки
        _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="accept"))
    with pytest.raises(ValueError, match="недоступно"):   # завершить до сдачи нельзя
        _run(ex.transition(pool, o["id"], actor_tg=BUYER, action="complete"))
    _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="start"))
    _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="deliver"))
    done = _run(ex.transition(pool, o["id"], actor_tg=BUYER, action="complete"))
    assert done["status"] == "completed" and done["completed_at"]
    hist = _run(ex.order_history(pool, cid, o["id"]))
    assert [e["to_status"] for e in hist["events"]] == ["requested", "accepted", "in_progress", "delivered",
                                                         "completed"]
    assert _run(ex.order_history(pool, cid + 999, o["id"])) is None, "чужое сообщество не видит заказ"
    n = _run(pool.fetchval(
        """SELECT COUNT(*) FROM cb_edges x JOIN cb_entities a ON a.id=x.src_id JOIN cb_entities b ON b.id=x.dst_id
           WHERE x.community_id=$1 AND x.rel='collaborated' AND x.provenance='computed'
             AND a.owner_tg_user_id=ANY($2::bigint[]) AND b.owner_tg_user_id=ANY($2::bigint[])""",
        cid, [BUYER, SELLER]))
    assert n == 2
    st = _run(ex.stats(pool, cid))
    assert st["completed"] == 1 and st["volume_rub"] == 15000.0 and st["completion_rate"] == 1.0


def test_reviews_and_dispute_resolution(pool, community):
    from services import community_exchange as ex
    cid = community["id"]
    _members(pool, cid)
    o = _run(ex.create_order(pool, cid, buyer_tg=BUYER, seller_tg=SELLER, title="Дизайн баннера"))
    with pytest.raises(ValueError, match="завершённому"):
        _run(ex.add_review(pool, o["id"], author_tg=BUYER, stars=5))
    _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="accept"))
    _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="deliver"))
    d = _run(ex.transition(pool, o["id"], actor_tg=BUYER, action="dispute", note="сдано не то"))
    assert d["status"] == "disputed"
    assert _run(pool.fetchval("SELECT reason FROM cb_disputes WHERE order_id=$1", o["id"])) == "сдано не то"
    with pytest.raises(ValueError):
        _run(ex.resolve_dispute(pool, cid, o["id"], resolution="nobody"))
    r = _run(ex.resolve_dispute(pool, cid, o["id"], resolution="buyer", note="работа не по ТЗ"))
    assert r["status"] == "cancelled" and r["event_id"]
    assert _run(ex.resolve_dispute(pool, cid, o["id"], resolution="seller")) is None, "второе решение не проходит"
    dis = _run(pool.fetchrow("SELECT status, resolution FROM cb_disputes WHERE order_id=$1", o["id"]))
    assert dict(dis) == {"status": "resolved", "resolution": "buyer"}
    # Отзыв по завершённому: один раз звёзды, текст дописывается, посторонний не может.
    o2 = _run(ex.create_order(pool, cid, buyer_tg=BUYER, seller_tg=SELLER, title="Ещё баннер"))
    for actor, act in ((SELLER, "accept"), (SELLER, "deliver"), (BUYER, "complete")):
        _run(ex.transition(pool, o2["id"], actor_tg=actor, action=act))
    rv = _run(ex.add_review(pool, o2["id"], author_tg=BUYER, stars=4))
    assert rv["target_tg"] == SELLER and rv["stars"] == 4
    with pytest.raises(ValueError, match="уже оценили"):
        _run(ex.add_review(pool, o2["id"], author_tg=BUYER, stars=1))
    assert _run(ex.add_review(pool, o2["id"], author_tg=BUYER, body="Быстро и аккуратно"))["body"]
    with pytest.raises(ValueError, match="участник сделки"):
        _run(ex.add_review(pool, o2["id"], author_tg=OTHER, stars=1))


def test_notice_is_claimed_once(pool, community):
    from services import community_exchange as ex
    cid = community["id"]
    _members(pool, cid)
    o = _run(ex.create_order(pool, cid, buyer_tg=BUYER, seller_tg=SELLER, title="Тексты"))
    got = _run(ex.pending_notices(pool, o["event_id"]))
    assert got and got["order"]["id"] == o["id"]
    assert _run(ex.pending_notices(pool, o["event_id"])) is None
    seller_kb = ex.markup_for(got["order"], "seller")
    assert [b["callback_data"] for row in seller_kb["inline_keyboard"] for b in row] == [
        f"cbo:accept:{o['id']}", f"cbo:decline:{o['id']}"]
    from bot.handlers.community_society import CbOrderCb, CbReviewCb
    assert CbOrderCb.unpack(f"cbo:accept:{o['id']}").oid == o["id"]
    assert CbReviewCb.unpack(ex.review_callback(o["id"], 5)).stars == 5


def test_trust_layers_score_and_visibility(pool, community):
    from services import community_exchange as ex
    from services import community_trust as trust
    cid = community["id"]
    _members(pool, cid)
    _run(pool.execute("UPDATE cb_members SET specialization='Таргет', company='Ромашка' "
                      "WHERE community_id=$1 AND tg_user_id=$2", cid, SELLER))
    p0 = _run(trust.profile(pool, cid, SELLER, viewer="owner"))
    assert p0["verified"] == [] and p0["declared"]["company"] == "Ромашка"
    v = _run(trust.verify(pool, cid, SELLER, field="identity", method="call", note="созвон 14.12"))
    _run(trust.verify(pool, cid, SELLER, field="company", method="public_source"))
    assert _run(pool.fetchval("SELECT verified FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                              cid, SELLER)) is True
    p1 = _run(trust.profile(pool, cid, SELLER, viewer="owner"))
    assert {x["field"] for x in p1["verified"]} == {"identity", "company"}
    assert any("личность подтверждена" in w for w in p1["explain"]) and p1["score"] > p0["score"]
    # Проигранный спор — минус с объяснением.
    o = _run(ex.create_order(pool, cid, buyer_tg=BUYER, seller_tg=SELLER, title="Сетап"))
    _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="accept"))
    _run(ex.transition(pool, o["id"], actor_tg=SELLER, action="deliver"))
    _run(ex.transition(pool, o["id"], actor_tg=BUYER, action="dispute"))
    _run(ex.resolve_dispute(pool, cid, o["id"], resolution="buyer"))
    p2 = _run(trust.profile(pool, cid, SELLER, viewer="owner"))
    assert p2["computed"]["disputes_lost"] == 1 and p2["score"] < p1["score"]
    assert any("проигранных споров: 1" in w for w in p2["explain"])
    # Отзыв подтверждения личности снимает ✅; строка остаётся в истории.
    assert _run(trust.revoke(pool, cid, v["id"], reason="ошибка")) is not None
    assert _run(trust.revoke(pool, cid, v["id"])) is None
    assert _run(pool.fetchval("SELECT verified FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                              cid, SELLER)) is False
    assert len(_run(trust.profile(pool, cid, SELLER, viewer="owner"))["revoked"]) == 1
    # Видимость.
    _run(pool.execute("UPDATE cb_members SET visibility='admins' WHERE community_id=$1 AND tg_user_id=$2",
                      cid, SELLER))
    assert _run(trust.profile(pool, cid, SELLER, viewer="member"))["hidden"] is True
    assert "скрыт" in trust.profile_text(_run(trust.profile(pool, cid, SELLER, viewer="member")))
    with pytest.raises(ValueError):
        _run(trust.verify(pool, cid, 999999, field="identity", method="call"))


def test_unanswered_request_expires_with_history(pool, community):
    from services import community_exchange as ex
    cid = community["id"]
    _members(pool, cid)
    o = _run(ex.create_order(pool, cid, buyer_tg=BUYER, seller_tg=SELLER, title="Старый"))
    _run(pool.execute("UPDATE cb_orders SET created_at=now() - interval '20 days' WHERE id=$1", o["id"]))
    assert _run(ex.expire_requests(pool)) >= 1
    h = _run(ex.order_history(pool, cid, o["id"]))
    assert h["status"] == "cancelled" and h["events"][-1]["note"] == "Исполнитель не ответил в срок"
