"""Хранилище жизненного цикла: версии, факты и сборка паспорта. Каждый запрос ограничен владельцем."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from services.resource_lifecycle import diagnosis, genome, history, passport, readiness, sources

log = logging.getLogger(__name__)
REVISIONS_SHOWN = 50


class LifecycleError(Exception):
    """Отказ с причиной для человека. conflicts — поля, которые разошлись."""

    def __init__(self, message: str, status: int = 400, conflicts: list | None = None):
        super().__init__(message)
        self.status, self.conflicts = status, conflicts


def now() -> datetime:
    return datetime.now(timezone.utc)


def _load(raw):
    return json.loads(raw) if isinstance(raw, str) else raw


async def lock(conn, owner_id: int, origin: str, ref: int) -> None:
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"rl:{owner_id}:{origin}:{ref}")


# ── Факты ────────────────────────────────────────────────────────────────────

def _fact(row) -> dict:
    return {**dict(row), "value": _load(row["value"])}


async def observe(pool, owner_id: int, origin: str, ref: int, observations: list[dict]) -> int:
    """Записать наблюдения {field, outcome, value?, source, reason?, at?}. Возвращает число перемен.

    Наблюдение старее известного факта ничего не меняет: ответы приходят не по порядку.
    """
    changed = 0
    async with pool.acquire() as conn, conn.transaction():
        await lock(conn, owner_id, origin, ref)
        known = {r["field"]: _fact(r) for r in await conn.fetch(
            "SELECT field, value, outcome, source, reason, at FROM rl_facts "
            "WHERE owner_id=$1 AND origin=$2 AND ref=$3", owner_id, origin, ref)}
        for o in observations:
            field, old = o["field"], known.get(o["field"])
            new = passport.newer(old, {"field": field, "value": o.get("value"), "outcome": o["outcome"],
                                       "source": o["source"], "reason": (o.get("reason") or "")[:300],
                                       "at": o.get("at") or now()})
            if new is None:
                continue
            known[field] = new
            args = (owner_id, origin, ref, field, json.dumps(new["value"], ensure_ascii=False), new["outcome"],
                    new["source"], new["reason"], new["at"])
            await conn.execute(
                """INSERT INTO rl_facts(owner_id,origin,ref,field,value,outcome,source,reason,at)
                   VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9)
                   ON CONFLICT (owner_id,origin,ref,field) DO UPDATE SET value=EXCLUDED.value,
                     outcome=EXCLUDED.outcome, source=EXCLUDED.source, reason=EXCLUDED.reason, at=EXCLUDED.at""",
                *args)
            if new["outcome"] != "attempting" and (
                    old is None or (old["value"], old["outcome"]) != (new["value"], new["outcome"])):
                changed += 1
                await conn.execute(
                    "INSERT INTO rl_fact_events(owner_id,origin,ref,field,value,outcome,source,reason,at) "
                    "VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9)", *args)
    return changed


async def note(pool, owner_id: int, ref: int, *observations: dict, origin: str = "farm") -> None:
    """Записать факт из исполнителя. Сбой учёта виден в журнале, но работу с Telegram не обрывает."""
    try:
        await observe(pool, owner_id, origin, ref, list(observations))
    except Exception:  # noqa: BLE001 - действие в Telegram уже произошло, терять его итог нельзя
        log.exception("resource_lifecycle: факт ресурса %s:%s не записан", origin, ref)


# ── Версии ───────────────────────────────────────────────────────────────────

async def revisions(conn, owner_id: int, origin: str, ref: int, limit: int = REVISIONS_SHOWN) -> list[dict]:
    rows = await conn.fetch(
        "SELECT rev, layer, note, created_at FROM rl_revisions WHERE owner_id=$1 AND origin=$2 AND ref=$3 "
        "ORDER BY rev DESC LIMIT $4", owner_id, origin, ref, limit)
    return [{"rev": r["rev"], "values": _load(r["layer"]), "note": r["note"], "at": r["created_at"].isoformat()}
            for r in rows]


async def revision(conn, owner_id: int, origin: str, ref: int, rev: int) -> dict:
    if rev == 0:  # человек открыл ресурс без собственных настроек
        return {}
    raw = await conn.fetchval(
        "SELECT layer FROM rl_revisions WHERE owner_id=$1 AND origin=$2 AND ref=$3 AND rev=$4",
        owner_id, origin, ref, rev)
    if raw is None:
        raise LifecycleError("Такой версии нет", 404)
    return _load(raw)


async def append(conn, owner_id: int, origin: str, ref: int, values: dict, text: str) -> int:
    """Добавить версию. Вызывать под `lock` в той же транзакции."""
    return await conn.fetchval(
        """INSERT INTO rl_revisions(owner_id,origin,ref,rev,layer,note)
           SELECT $1,$2,$3,COALESCE(max(rev),0)+1,$4::jsonb,$5 FROM rl_revisions
            WHERE owner_id=$1 AND origin=$2 AND ref=$3 RETURNING rev""",
        owner_id, origin, ref, json.dumps(values, ensure_ascii=False), text[:300])


async def reconcile(conn, owner_id: int, origin: str, ref: int, head: dict | None, target: dict,
                    base_rev: int | None) -> tuple[dict, bool]:
    """Согласовать правку с действующей версией. Возвращает (что сохранить, было ли слияние)."""
    if base_rev is None or head is None or base_rev == head["rev"]:
        return target, False
    base = await revision(conn, owner_id, origin, ref, base_rev)
    merged, clash = history.merge(base, target, head["values"])
    if clash:
        raise LifecycleError("Настройки уже изменили в другом окне: " + ", ".join(c["label"] for c in clash),
                             409, clash)
    return merged, True


async def save_overrides(pool, owner_id: int, origin: str, ref: int, changes: dict, *, base_rev: int | None,
                         text: str = "") -> dict:
    """Изменить собственные настройки ресурса. None снимает настройку, и поле снова наследуется."""
    if not changes:
        raise LifecycleError("Нет изменений")
    async with pool.acquire() as conn, conn.transaction():
        await lock(conn, owner_id, origin, ref)
        found = await sources.load(conn, owner_id, origin, [ref])
        if not found:
            raise LifecycleError("Ресурс не найден", 404)
        kind = found[0]["kind"]
        clean, errors = genome.clean(changes, layer="resource", kind=kind)
        if errors:
            raise LifecycleError(". ".join(errors.values()))
        past = await revisions(conn, owner_id, origin, ref, 1)
        head = past[0] if past else None
        opened = head["values"] if head else {}
        if base_rev is not None and head and base_rev != head["rev"]:
            opened = await revision(conn, owner_id, origin, ref, base_rev)
        target, merged = await reconcile(conn, owner_id, origin, ref, head, genome.apply(opened, clean), base_rev)
        rev = head["rev"] if head else 0
        if target != (head["values"] if head else {}):
            rev = await append(conn, owner_id, origin, ref, target, text or "Правка настроек ресурса")
    return {"rev": rev, "merged": merged}


async def restore_overrides(pool, owner_id: int, origin: str, ref: int, rev: int, *, base_rev: int) -> dict:
    """Вернуть настройки версии rev новой версией. Действующую версию человек должен был видеть."""
    async with pool.acquire() as conn, conn.transaction():
        await lock(conn, owner_id, origin, ref)
        if not await sources.load(conn, owner_id, origin, [ref]):
            raise LifecycleError("Ресурс не найден", 404)
        past = await revisions(conn, owner_id, origin, ref, 1)
        if not past or past[0]["rev"] != base_rev:
            raise LifecycleError("Настройки изменились. Обновите историю и сравните версии ещё раз", 409)
        old = await revision(conn, owner_id, origin, ref, rev)
        if old == past[0]["values"]:
            return {"rev": base_rev, "changed": False}
        return {"rev": await append(conn, owner_id, origin, ref, old, f"Восстановлена версия {rev}"), "changed": True}


async def overrides(pool, owner_id: int, origin: str, refs: list[int]) -> dict[int, dict]:
    rows = await pool.fetch(
        "SELECT DISTINCT ON (ref) ref, rev, layer FROM rl_revisions WHERE owner_id=$1 AND origin=$2 "
        "AND ref=ANY($3::bigint[]) ORDER BY ref, rev DESC", owner_id, origin, refs)
    return {r["ref"]: {"rev": r["rev"], "values": _load(r["layer"])} for r in rows}


# ── Сборка ───────────────────────────────────────────────────────────────────

async def assemble(pool, owner_id: int, origin: str, wanted: list[int] | None = None) -> list[dict]:
    """Ресурсы источника с итоговой конфигурацией, фактами и выводом о готовности."""
    items = await sources.load(pool, owner_id, origin, wanted)
    refs = [i["ref"] for i in items]
    own = await overrides(pool, owner_id, origin, refs)
    stored: dict[int, dict] = {}
    for r in await pool.fetch(
            "SELECT ref, field, value, outcome, source, reason, at FROM rl_facts "
            "WHERE owner_id=$1 AND origin=$2 AND ref=ANY($3::bigint[])", owner_id, origin, refs):
        stored.setdefault(r["ref"], {})[r["field"]] = _fact(r)
    at = now()
    for item in items:
        top = own.get(item["ref"], {"rev": 0, "values": {}})
        layers = [*item.pop("layers"), ("resource", top["values"])]
        item["key"] = f"{origin}:{item['ref']}"
        item["rev"] = top["rev"]
        item["overrides"] = top["values"]
        item["config"] = genome.resolve(item["kind"], layers)
        item["facts"] = {**item["facts"], **stored.get(item["ref"], {})}
        item["assessment"] = readiness.assess(item["kind"], genome.values_of(item["config"]), item["facts"],
                                              item["runtime"], at)
    return items


async def one(pool, owner_id: int, origin: str, ref: int) -> dict:
    found = await assemble(pool, owner_id, origin, [ref])
    if not found:
        raise LifecycleError("Ресурс не найден", 404)
    return found[0]


async def overview(pool, owner_id: int, origin: str) -> dict:
    items = await assemble(pool, owner_id, origin)
    counts = dict.fromkeys(readiness.VERDICTS, 0)
    for i in items:
        counts[i["assessment"]["verdict"]] += 1
    return {"origin": origin, "total": await sources.count(pool, owner_id, origin), "shown": len(items),
            "counts": counts, "labels": readiness.VERDICTS, "causes": diagnosis.root_causes(items),
            "single_points": diagnosis.single_points(items),
            "items": [{"key": i["key"], "origin": origin, "ref": str(i["ref"]), "kind": i["kind"],
                       "title": i["title"], "address": i["address"], "status_label": i["status_label"],
                       "verdict": i["assessment"]["verdict"], "label": i["assessment"]["label"],
                       "met": i["assessment"]["met"], "of": i["assessment"]["total"],
                       "first": next((p["title"] + ": " + p["why"] for p in diagnosis.problems(i["assessment"])), "")}
                      for i in items]}


async def passport_view(pool, owner_id: int, origin: str, ref: int) -> dict:
    item = await one(pool, owner_id, origin, ref)
    past = await revisions(pool, owner_id, origin, ref, REVISIONS_SHOWN + 1)
    config = []
    for key, field in genome.FIELDS.items():
        if item["kind"] not in field.kinds or (key not in item["config"] and "resource" not in field.layers):
            continue
        got = item["config"].get(key)
        config.append({
            "field": key, "label": field.label, "value": got["value"] if got else None,
            "text": genome.show(key, got["value"] if got else None),
            "layer": genome.LAYER_RU[got["layer"]] if got else None, "own": key in item["overrides"],
            "editable": "resource" in field.layers,
            "shadowed": [{"layer": genome.LAYER_RU[s["layer"]], "text": genome.show(key, s["value"])}
                         for s in (got["shadowed"] if got else [])],
            "since": history.origin(past, key) if key in item["overrides"] else None})
    events = await pool.fetch(
        "SELECT field, value, outcome, source, reason, at FROM rl_fact_events "
        "WHERE owner_id=$1 AND origin=$2 AND ref=$3 ORDER BY id DESC LIMIT 50", owner_id, origin, ref)
    requests = await pool.fetch(
        "SELECT id, kind, status, note, created_at, finished_at FROM rl_requests "
        "WHERE owner_id=$1 AND origin=$2 AND ref=$3 ORDER BY id DESC LIMIT 5", owner_id, origin, ref)
    return {
        "key": item["key"], "origin": origin, "origin_label": sources.ORIGINS[origin], "ref": str(ref),
        "kind": item["kind"], "title": item["title"], "address": item["address"],
        "status_label": item["status_label"], "created_at": item["created_at"].isoformat(),
        "can_verify": item["tended"] or origin != "farm", "can_repair": item["tended"], "rev": item["rev"], "assessment": item["assessment"],
        "facts": passport.card(item["kind"], item["config"], item["facts"], now()), "config": config,
        "conflicts": genome.conflicts(item["kind"], genome.values_of(item["config"])),
        "revisions": [{"rev": r["rev"], "note": r["note"], "at": r["at"],
                       "changes": history.diff(past[i + 1]["values"] if i + 1 < len(past) else {}, r["values"])}
                      for i, r in enumerate(past[:REVISIONS_SHOWN])],
        "events": [{"label": passport.label(e["field"]),
                    "text": genome.show(e["field"], _load(e["value"])) if e["outcome"] in ("confirmed", "recorded")
                    else e["reason"] or passport.STATES["unknown"],
                    "ok": e["outcome"] in ("confirmed", "recorded"), "source": e["source"],
                    "at": e["at"].isoformat()} for e in events],
        "requests": [{"id": str(r["id"]), "kind": r["kind"], "status": r["status"], "note": r["note"],
                      "at": (r["finished_at"] or r["created_at"]).isoformat()} for r in requests]}
