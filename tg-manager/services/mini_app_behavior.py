"""Поведенческая аналитика — маршруты мини-аппа.

Баллы внимания, привычки и экосистемы, аномалии и память поиска считает
`services/behavioral_engine`, а показывал их только бот («Поведенческая
аналитика» в меню). В мини-аппе — ГЛАВНОМ интерфейсе (docs/INTENT.md,
замысел 3) — их не было: подсчёт идёт, а владельцу он невидим (замыслы 6
и 8).

* `GET /api/miniapp/behavior` — верх списка по выбранному баллу.
* `GET /api/miniapp/behavior/anomalies` — что выбилось из привычного.
* `GET /api/miniapp/behavior/keywords` — память поиска владельца.
"""
from __future__ import annotations

from aiohttp import web

SCORES: dict[str, str] = {
    "attention": "attention_score",
    "habit": "habit_score",
    "ecosystem": "ecosystem_score",
}
SCORE_TITLES: dict[str, str] = {
    "attention": "Внимание",
    "habit": "Привычка",
    "ecosystem": "Экосистема",
}
TOP_CAP = 20
ANOMALY_CAP = 20


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты поведенческой аналитики."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _list_limit, log

    async def behavior(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        key = request.query.get("score") or "attention"
        if key not in SCORES:
            return _err("Балл: «attention», «habit» или «ecosystem»", 400)
        limit = _list_limit(request, 10, TOP_CAP)
        from services import behavioral_engine as _be
        try:
            rows = await _be.get_top_entities(pool, uid, SCORES[key], limit)
            names = await _be.label_entities(
                pool, uid, [(r["entity_type"], int(r["entity_id"])) for r in rows])
        except Exception as exc:
            log.exception("behavior uid=%d", uid)
            return _owner_reason.response(exc)
        out = []
        for r in rows:
            kind = r["entity_type"]
            ent_id = int(r["entity_id"])
            out.append({
                "entity_type": kind,
                "entity_type_ru": _be.ENTITY_TYPE_RU.get(kind, kind),
                "entity_id": ent_id,
                "label": names.get((kind, ent_id), ""),
                "attention": float(r["attention_score"] or 0),
                "habit": float(r["habit_score"] or 0),
                "ecosystem": float(r["ecosystem_score"] or 0),
                "decay": float(r["decay_rate"] or 0),
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            })
        return _json_resp({
            "score": key,
            "score_title": SCORE_TITLES[key],
            "scores": [{"key": k, "title": t} for k, t in SCORE_TITLES.items()],
            "entities": out,
        })

    async def anomalies(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, ANOMALY_CAP, 100)
        from services import behavioral_engine as _be
        try:
            rows = await pool.fetch(
                "SELECT entity_type, entity_id, meta, occurred_at "
                "FROM behavioral_events WHERE owner_id=$1 AND event_type='anomaly' "
                "ORDER BY occurred_at DESC LIMIT $2", int(uid), limit)
            names = await _be.label_entities(
                pool, uid, [(r["entity_type"], int(r["entity_id"])) for r in rows])
        except Exception as exc:
            log.exception("behavior anomalies uid=%d", uid)
            return _owner_reason.response(exc)
        import json as _json
        out = []
        for r in rows:
            kind = r["entity_type"]
            ent_id = int(r["entity_id"])
            meta = r["meta"]
            if isinstance(meta, str):
                try:
                    meta = _json.loads(meta)
                except Exception:
                    meta = {}
            out.append({
                "entity_type": kind,
                "entity_type_ru": _be.ENTITY_TYPE_RU.get(kind, kind),
                "entity_id": ent_id,
                "label": names.get((kind, ent_id), ""),
                "meta": meta if isinstance(meta, dict) else {},
                "occurred_at": r["occurred_at"].isoformat() if r["occurred_at"] else None,
            })
        return _json_resp({"anomalies": out})

    async def keywords(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 15, 100)
        from services import behavioral_engine as _be
        try:
            rows = await _be.get_search_memory(pool, uid, limit)
        except Exception as exc:
            log.exception("behavior keywords uid=%d", uid)
            return _owner_reason.response(exc)
        # Балл близости владельцу ничего не говорит, а дата последнего поиска
        # до сих пор не показывалась вовсе. Слова считает сервер — тот же
        # текст увидит и бот, если память поиска понадобится ему.
        return _json_resp({"keywords": [{
            "keyword": r["keyword"],
            "count": int(r["search_count"] or 0),
            "affinity": float(r["affinity_score"] or 0),
            "affinity_words": _be.search_affinity_words(r["affinity_score"]),
            "days_ago": _be.search_days_ago(r["last_searched"]),
            "when_words": _be.search_when_words(
                _be.search_days_ago(r["last_searched"])),
            "last_searched": (r["last_searched"].isoformat()
                              if r["last_searched"] else None),
        } for r in rows]})

    app.router.add_get("/api/miniapp/behavior", behavior)
    app.router.add_get("/api/miniapp/behavior/anomalies", anomalies)
    app.router.add_get("/api/miniapp/behavior/keywords", keywords)
