"""Карточка клиента в CRM: всё для GET /api/miniapp/uch/contacts/{id}/crm.

ЗАЧЕМ. Карточка открывалась 4–6 секунд (журнал медленных ответов прода,
20–24.12.2026): десяток независимых чтений шли одно за другим — сделка,
лента, история этапов, обещания, договорённости, профиль клиента, расчёт,
факты из переписки. Здесь сделка читается первой (от неё зависят факты из
переписки), а остальное — одновременно. Набор полей ответа тот же.

ПРАВИЛА. Каждая часть, кроме сделки и ленты, fail-soft: её сбой пишется в
лог, а карточка открывается без этого блока, как и раньше.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)


async def _history(pool, uid, cid, crm):
    try:
        from services.contacts_hub.crm_engine import get_stage_history
        return {"history": await get_stage_history(pool, uid, cid) if crm else []}
    except Exception:
        log.warning("uch_crm_get: история этапов недоступна", exc_info=True)
        return {"history": []}


async def _promises(pool, uid, cid):
    out = {}
    try:
        from services.crm_promises import list_for_contact, list_wishes
        out["promises"] = await list_for_contact(pool, uid, cid)
        out["wishes"] = await list_wishes(pool, uid, cid)
    except Exception:
        log.warning("uch_crm_get: обещания недоступны", exc_info=True)
        out["promises"] = []
    return out


async def _pacts(pool, uid, cid):
    out = {}
    try:
        from services import deal_pacts, pact_reputation
        out["pacts"] = await deal_pacts.for_contact(pool, uid, cid)
        out["pact_send"] = deal_pacts.send_enabled()
        out["pact_word"] = (await pact_reputation.safe_for_owner(pool, uid) or {}).get("line")
    except Exception:
        log.warning("uch_crm_get: договорённости недоступны", exc_info=True)
        out["pacts"] = []
    return out


async def _shared_profile(pool, uid, cid):
    try:
        from services import client_profile
        if not client_profile.enabled():
            return {"shared_profile": None}
        tg = await pool.fetchval(
            "SELECT telegram_user_id FROM unified_contacts WHERE id = $1::uuid AND owner_id = $2",
            str(cid), int(uid))
        if not tg:
            return {"shared_profile": None}
        return {"shared_profile": await client_profile.shared_with(pool, uid, int(tg)) or None}
    except Exception:
        log.warning("uch_crm_get: профиль клиента недоступен", exc_info=True)
        return {"shared_profile": None}


async def _economics(pool, uid, cid):
    try:
        from services.crm_client_cost import economics
        eco = await economics(pool, uid, cid)
        return {"economics": eco} if eco and eco.get("losing") else {}
    except Exception:
        log.warning("uch_crm_get: расчёт клиента недоступен", exc_info=True)
        return {}


async def _from_chat(pool, uid, cid, crm):
    try:
        from services import crm_evidence
        ev = await crm_evidence.for_contact(pool, uid, cid, crm)
        return {"from_chat": ev} if ev and (ev.get("facts") or ev.get("suggestion")) else {}
    except Exception:
        log.warning("uch_crm_get: разбор переписки недоступен", exc_info=True)
        return {}


async def _currency(pool, uid, crm):
    if crm:
        return {}
    # Валюта, в которой ляжет новая сделка, — чтобы экран не предлагал рубли,
    # когда сервер запишет другую.
    from services.contacts_hub.crm_engine import _owner_currency
    return {"currency_default": await _owner_currency(pool, uid)}


async def _showcase(pool, uid, cid):
    """Личная витрина клиента (crm_site, Д2): ссылка, только если сайт опубликован."""
    try:
        from services import crm_site
        from services.mini_app_crm_tools import site_base
        slug, published = await crm_site.state(pool, uid)
        param = crm_site.showcase_param(slug, cid) if slug and published else None
        base = site_base()
        return {"showcase_url": f"{crm_site.page_url(base, slug)}?for={param}" if param and base else None}
    except Exception:
        log.warning("uch_crm_get: витрина недоступна", exc_info=True)
        return {"showcase_url": None}


async def card(pool, uid: int, cid: str) -> dict:
    """Ответ карточки. Сбой сделки, ленты или валюты — исключение, как раньше."""
    from services.contacts_hub.crm_engine import get_crm_data, get_crm_activity

    crm = await get_crm_data(pool, uid, cid)
    activity, *parts = await asyncio.gather(
        get_crm_activity(pool, uid, cid),
        _history(pool, uid, cid, crm),
        _promises(pool, uid, cid),
        _pacts(pool, uid, cid),
        _shared_profile(pool, uid, cid),
        _economics(pool, uid, cid),
        _from_chat(pool, uid, cid, crm),
        _currency(pool, uid, crm),
        _showcase(pool, uid, cid),
    )
    out = {"crm": crm, "activity": activity}
    for p in parts:
        out.update(p)
    return out
