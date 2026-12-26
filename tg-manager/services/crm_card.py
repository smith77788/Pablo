"""Карточка клиента в CRM: всё для GET /api/miniapp/uch/contacts/{id}/crm.

ЗАЧЕМ. Карточка открывалась 4–6 секунд (журнал медленных ответов прода,
20–24.12.2026): десяток независимых чтений шли одно за другим — сделка,
лента, история этапов, обещания, договорённости, профиль клиента, расчёт,
факты из переписки. Здесь сделка читается первой (от неё зависят факты из
переписки), а остальное — одновременно. Набор полей ответа тот же.

ПРАВИЛА. Каждая часть, кроме сделки и ленты, fail-soft: в лог идёт только
фиксированная отметка о сбое без текста исключения и данных клиента,
а карточка помечает непроверенные блоки и сохраняет успешные чтения.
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
        log.warning("uch_crm_get: история этапов недоступна")
        return {"history": [], "unavailable_sections": ["history"]}


async def _promises(pool, uid, cid):
    out = {"promises": [], "wishes": [], "unavailable_sections": []}
    try:
        from services.crm_promises import list_for_contact
        out["promises"] = await list_for_contact(pool, uid, cid)
    except Exception:
        log.warning("uch_crm_get: обещания недоступны")
        out["unavailable_sections"].append("promises")
    try:
        from services.crm_promises import list_wishes
        out["wishes"] = await list_wishes(pool, uid, cid)
    except Exception:
        log.warning("uch_crm_get: желания недоступны")
        out["unavailable_sections"].append("wishes")
    return out


async def _pacts(pool, uid, cid):
    out = {"pacts": [], "pact_send": False, "unavailable_sections": []}
    try:
        from services import deal_pacts
        out["pacts"] = await deal_pacts.for_contact(pool, uid, cid)
    except Exception:
        log.warning("uch_crm_get: договорённости недоступны")
        out["unavailable_sections"].append("pacts")
    else:
        try:
            out["pact_send"] = deal_pacts.send_enabled()
        except Exception:
            log.warning("uch_crm_get: настройки подтверждения недоступны")
            out["unavailable_sections"].append("pact_send")
    try:
        from services import pact_reputation
        out["pact_word"] = (await pact_reputation.for_owner(pool, uid) or {}).get("line")
    except Exception:
        log.warning("uch_crm_get: сводка договорённостей недоступна")
        out["unavailable_sections"].append("pact_word")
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
        log.warning("uch_crm_get: профиль клиента недоступен")
        return {"shared_profile": None, "unavailable_sections": ["shared_profile"]}


async def _economics(pool, uid, cid):
    try:
        from services.crm_client_cost import economics
        eco = await economics(pool, uid, cid)
        return {"economics": eco} if eco and eco.get("losing") else {}
    except Exception:
        log.warning("uch_crm_get: расчёт клиента недоступен")
        return {"unavailable_sections": ["economics"]}


async def _from_chat(pool, uid, cid, crm):
    try:
        from services import crm_evidence
        ev = await crm_evidence.for_contact(pool, uid, cid, crm)
        return {"from_chat": ev} if ev and (ev.get("facts") or ev.get("suggestion")) else {}
    except Exception:
        log.warning("uch_crm_get: разбор переписки недоступен")
        return {"unavailable_sections": ["from_chat"]}


async def _currency(pool, uid, crm):
    if crm:
        return {}
    # Валюта, в которой ляжет новая сделка, — чтобы экран не предлагал рубли,
    # когда сервер запишет другую.
    from services.contacts_hub.crm_engine import _owner_currency
    return {"currency_default": await _owner_currency(pool, uid)}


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
    )
    out = {"crm": crm, "activity": activity}
    unavailable = []
    for part in parts:
        unavailable.extend(part.pop("unavailable_sections", []))
        out.update(part)
    out["unavailable_sections"] = unavailable
    return out
