"""Проекты Парсера материалов в Postgres.

Состояние выводится, а не отмечается: у результата записано, из чего он
посчитан (`stamp`), у сведённой записи — от чего она зависит (`dep`). Не
совпало — пересчитываем именно её. Поэтому обрыв на любом шаге лечится
повторным `settle`, а правка одного источника не трогает остальные записи.
Каждый запрос скоупится владельцем: дверь одна — `_project`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from services.doclab import LabError, blocks, compiler, conflict, proof, twin
from services.doclab import engine as en
from services.doclab import source as src
from services.doclab import structure as st

MAX_PROJECTS = 50
MAX_MATERIALS = 30
MAX_VERSIONS = 30
MAX_PROJECT_ROWS = 60_000
MAX_OWNER_BYTES = 200 * 1024 * 1024
ORIGIN = {"own": "мой материал", "given": "мне разрешили его использовать", "public": "открытый источник"}
# Менять при изменении правил извлечения: старые результаты пересчитаются сами.
ENGINE = "1"


log = logging.getLogger(__name__)
_heavy = ThreadPoolExecutor(2, "doclab")


async def _cpu(fn: Callable[..., Any], *a: Any) -> Any:
    """Счёт — в своих двух потоках: общий пул нужен и остальному боту."""
    return await asyncio.get_running_loop().run_in_executor(_heavy, fn, *a)


class NotFound(LabError):
    pass


class Stale(LabError):
    pass


def _js(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def _j(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)


async def _project(conn: Any, owner: int, pid: int, *, lock: bool = False) -> dict[str, Any]:
    r = await conn.fetchrow("SELECT * FROM dl_projects WHERE id=$1 AND owner_id=$2" + (" FOR UPDATE" if lock else ""), pid, owner)
    if not r:
        raise NotFound("Проект не найден")
    return {**dict(r), "families": _js(r["families"])}


async def _schema(conn: Any, pid: int, sid: int) -> dict[str, Any]:
    r = await conn.fetchrow("SELECT * FROM dl_schemas WHERE id=$1 AND project_id=$2", sid, pid)
    if not r:
        raise NotFound("Версия схемы не найдена")
    return {**dict(r), "body": _js(r["body"]), "chain": _js(r["chain"])}


async def _material(conn: Any, pid: int, mid: int) -> dict[str, Any]:
    r = await conn.fetchrow("SELECT * FROM dl_materials WHERE id=$1 AND project_id=$2 AND revoked_at IS NULL", mid, pid)
    if not r:
        raise NotFound("Материал не найден")
    return {**dict(r), "answers": _js(r["answers"])}


def _digest(schema: Any, chain: Any) -> str:
    return src.digest([schema, chain])


async def _add_schema(conn: Any, pid: int, body: dict[str, Any], chain: list[dict[str, Any]], reason: str) -> int:
    sid = await conn.fetchval("INSERT INTO dl_schemas(project_id, body, chain, digest, reason) VALUES($1,$2::jsonb,$3::jsonb,$4,$5) RETURNING id",
                              pid, _j(body), _j(chain), _digest(body, chain), reason[:200])
    await conn.execute("UPDATE dl_projects SET schema_id=$2, updated_at=now() WHERE id=$1", pid, sid)
    return sid


async def _add_version(conn: Any, owner: int, mid: int, name: str, data: bytes, layer: src.Layer) -> int:
    fd = hashlib.sha256(data).hexdigest()
    last = await conn.fetchrow("SELECT n, layer_digest FROM dl_versions WHERE material_id=$1 ORDER BY n DESC LIMIT 1", mid)
    ld = src.digest(layer)
    if last and last["layer_digest"] == ld:
        raise LabError("Содержимое не изменилось — новая версия не нужна")
    if last and last["n"] >= MAX_VERSIONS:
        raise LabError(f"У материала уже {MAX_VERSIONS} версий — добавьте его как новый материал")
    body = _j(layer)
    size = len(body.encode())
    kept = await conn.fetchval("SELECT COALESCE(SUM(v.bytes), 0) FROM dl_versions v JOIN dl_materials m ON m.id=v.material_id "
                               "JOIN dl_projects p ON p.id=m.project_id WHERE p.owner_id=$1", owner)
    if kept + size > MAX_OWNER_BYTES:
        raise LabError(f"Материалы заняли бы больше {MAX_OWNER_BYTES // 1024 // 1024} МБ — удалите ненужные проекты")
    return await conn.fetchval("INSERT INTO dl_versions(material_id, n, file_name, file_digest, layer_digest, layer, rows, bytes) "
                               "VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8) RETURNING id",
                               mid, (last["n"] if last else 0) + 1, name[:200], fd, ld, body, _rows(layer), size)


def _rows(layer: src.Layer) -> int:
    return sum(len(g["rows"]) for g in layer["grids"])


def _origin(v: str) -> str:
    if v not in ORIGIN:
        raise LabError("Укажите, на каком основании вы используете материал")
    return v


# ── Создание и материалы ────────────────────────────────────────────────────

async def create(pool: Any, owner: int, goal: str, name: str, data: bytes, origin: str) -> int:
    """Проект из образца: слой → схема. Ничего не извлекается, пока владелец не подтвердит правила."""
    _origin(origin)
    layer = await _cpu(src.read, name, data)
    got = await _cpu(compiler.compile_goal, goal, layer)
    body = compiler.check_schema(got["schema"])
    body["unclear"], body["missing"] = got["unclear"], got["missing"]
    chain = _default_chain(body)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(590, hashtext($1::text))", str(owner))
        if await conn.fetchval("SELECT COUNT(*) FROM dl_projects WHERE owner_id=$1", owner) >= MAX_PROJECTS:
            raise LabError(f"Проектов уже {MAX_PROJECTS} — удалите ненужные")
        title = (goal.strip() or name or "Разбор материала")[:80]
        pid = await conn.fetchval("INSERT INTO dl_projects(owner_id, title) VALUES($1,$2) RETURNING id", owner, title)
        mid = await conn.fetchval("INSERT INTO dl_materials(project_id, title, origin) VALUES($1,$2,$3) RETURNING id", pid, (name or "Текст")[:120], origin)
        await _add_version(conn, owner, mid, name, data, layer)
        await _add_schema(conn, pid, body, chain, "Собрано по описанию и образцу")
    return pid


def _default_chain(body: dict[str, Any]) -> list[dict[str, Any]]:
    chain = json.loads(_j(blocks.DEFAULT))
    if not any(f["key"] for f in body["fields"]):
        chain = [b for b in chain if b["type"] != "compare"]
    rules = [{"field": f["id"], "rule": "required"} for f in body["fields"] if f["required"]]
    rules += [{"field": c["field"], "rule": c["op"], "value": c["value"]} for c in body.get("checks") or []]
    for b in chain:
        if b["type"] == "check":
            b["rules"] = rules
    return blocks.check_chain(chain, body)


async def add_material(pool: Any, owner: int, pid: int, name: str, data: bytes, origin: str, mid: int | None = None) -> int:
    layer = await _cpu(src.read, name, data)
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=True)
        # Считаются действующие версии остальных материалов: замена своей версии места не добавляет.
        rows = await conn.fetchval("SELECT COALESCE(SUM(rows), 0) FROM (SELECT DISTINCT ON (v.material_id) v.rows FROM dl_versions v "
                                   "JOIN dl_materials m ON m.id=v.material_id WHERE m.project_id=$1 AND m.id IS DISTINCT FROM $2::bigint "
                                   "ORDER BY v.material_id, v.n DESC) t", pid, mid)
        if rows + _rows(layer) > MAX_PROJECT_ROWS:
            raise LabError(f"В проекте было бы больше {MAX_PROJECT_ROWS} строк — начните новый проект")
        if mid:
            await _material(conn, pid, mid)
        else:
            _origin(origin)
            if await conn.fetchval("SELECT COUNT(*) FROM dl_materials WHERE project_id=$1 AND revoked_at IS NULL", pid) >= MAX_MATERIALS:
                raise LabError(f"Материалов уже {MAX_MATERIALS} — начните новый проект")
            mid = await conn.fetchval("INSERT INTO dl_materials(project_id, title, origin) VALUES($1,$2,$3) RETURNING id", pid, (name or "Текст")[:120], origin)
        await _add_version(conn, owner, mid, name, data, layer)
        await conn.execute("UPDATE dl_projects SET updated_at=now() WHERE id=$1", pid)
    return mid


async def answer(pool: Any, owner: int, pid: int, mid: int, field: str, kind: str, value: str) -> None:
    """Ответ относится к источнику и действует на его следующие версии, но не на чужие материалы."""
    async with pool.acquire() as conn, conn.transaction():
        p = await _project(conn, owner, pid, lock=True)
        m = await _material(conn, pid, mid)
        body = (await _schema(conn, pid, p["schema_id"]))["body"]
        f = next((x for x in body["fields"] if x["id"] == field), None)
        if not f:
            raise NotFound("Такого поля в схеме нет")
        a = m["answers"]
        if kind == "reading":
            if value not in en.vl.READERS[f["type"]]:
                raise LabError("Такого прочтения нет")
            a.setdefault("readings", {})[field] = value
        elif kind in ("column", "absent"):
            a.setdefault("columns", {})[field] = value[:200]
        elif kind == "link":
            a["links_off"] = [*[x for x in a.get("links_off", []) if x != value], value[:300]][-20:]
        elif kind == "reset":
            a = {}
        else:
            raise LabError("Неизвестный вопрос")
        await conn.execute("UPDATE dl_materials SET answers=$2::jsonb WHERE id=$1", mid, _j(a))


async def revoke(pool: Any, owner: int, pid: int, mid: int) -> None:
    """Отзыв разрешения: содержимое, выводы и история, где участвовал материал, удаляются."""
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=True)
        await _material(conn, pid, mid)
        await conn.execute("DELETE FROM dl_versions WHERE material_id=$1", mid)
        await conn.execute("UPDATE dl_materials SET revoked_at=now(), answers='{}'::jsonb WHERE id=$1", mid)
        await conn.execute("DELETE FROM dl_entity_log WHERE project_id=$1 AND $2=ANY(materials)", pid, mid)
        await conn.execute("DELETE FROM dl_entities WHERE project_id=$1 AND $2=ANY(materials)", pid, mid)
        # Образцы значений в схемах могли прийти из этого материала: оставляем только правила.
        for r in await conn.fetch("SELECT id, body, chain FROM dl_schemas WHERE project_id=$1", pid):
            body = _js(r["body"])
            for f in body["fields"]:
                f["profile"] = {k: v for k, v in f.get("profile", {}).items() if k not in ("vocab", "num")}
            await conn.execute("UPDATE dl_schemas SET body=$2::jsonb, digest=$3 WHERE id=$1", r["id"], _j(body), _digest(body, _js(r["chain"])))


async def delete(pool: Any, owner: int, pid: int) -> None:
    if await pool.execute("DELETE FROM dl_projects WHERE id=$1 AND owner_id=$2", pid, owner) != "DELETE 1":
        raise NotFound("Проект не найден")


# ── Схема ───────────────────────────────────────────────────────────────────

async def recompile(pool: Any, owner: int, pid: int, goal: str) -> dict[str, Any]:
    """Новая схема по новому описанию. Не сохраняется: сначала владелец видит правила."""
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        r = await conn.fetchrow("SELECT v.layer FROM dl_versions v JOIN dl_materials m ON m.id=v.material_id "
                                "WHERE m.project_id=$1 AND m.revoked_at IS NULL ORDER BY m.id, v.n DESC LIMIT 1", pid)
    if not r:
        raise LabError("В проекте нет материалов — добавьте образец")
    got = await _cpu(compiler.compile_goal, goal, _js(r["layer"]))
    return {**got, "schema": compiler.check_schema(got["schema"])}


async def save_schema(pool: Any, owner: int, pid: int, base: int, body: Any, chain: Any, reason: str = "") -> int:
    try:
        clean = compiler.check_schema(body)
        ch = blocks.check_chain(chain, clean)
    except (TypeError, AttributeError, KeyError, ValueError):
        raise LabError("Схема не разобрана — обновите экран") from None
    async with pool.acquire() as conn, conn.transaction():
        p = await _project(conn, owner, pid, lock=True)
        if p["schema_id"] != base:
            raise Stale("Схему уже изменили на другом устройстве — откройте проект заново")
        cur = await _schema(conn, pid, base)
        if _digest(clean, ch) == _digest({k: cur["body"].get(k) for k in clean}, cur["chain"]):
            return base
        return await _add_schema(conn, pid, clean, ch, reason or "Ваша правка")


async def restore_schema(pool: Any, owner: int, pid: int, base: int, sid: int) -> int:
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        old = await _schema(conn, pid, sid)
    return await save_schema(pool, owner, pid, base, old["body"], old["chain"], f"Возврат к версии от {old['created_at']:%d.%m.%Y %H:%M}")


async def schemas(pool: Any, owner: int, pid: int) -> list[dict[str, Any]]:
    async with pool.acquire() as conn:
        p = await _project(conn, owner, pid)
        rows = await conn.fetch("SELECT id, reason, created_at, jsonb_array_length(body->'fields') AS fields, jsonb_array_length(chain) AS blocks "
                                "FROM dl_schemas WHERE project_id=$1 ORDER BY id DESC LIMIT 100", pid)
    return [{**dict(r), "created_at": r["created_at"].isoformat(), "now": r["id"] == p["schema_id"]} for r in rows]


async def start(pool: Any, owner: int, pid: int) -> None:
    if await pool.execute("UPDATE dl_projects SET status='active', updated_at=now() WHERE id=$1 AND owner_id=$2", pid, owner) != "UPDATE 1":
        raise NotFound("Проект не найден")


# ── Пересчёт ────────────────────────────────────────────────────────────────

def _work(schema: dict[str, Any], chain: list[dict[str, Any]], layer: src.Layer, answers: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[int, str, str, str]]]:
    """Чистая работа одного материала: в потоке, без базы."""
    res = en.run(schema, layer, answers)
    rows, report = blocks.process(chain, schema, res["rows"])
    out = []
    for i, r in enumerate(rows):
        key = conflict.entity_key(schema, r)
        # Отпечаток — только смысл строки: сдвиг на строку вниз ничего не меняет.
        h = src.digest([r["v"], r["x"], r.get("ok", []), (r.get("bad") or {}).get("fix")])[:24]
        out.append((i, key[:900], h, _j(r)))
    meta = {"parts": res["parts"], "questions": res["questions"], "losses": res["losses"], "digest": res["digest"], "blocks": report,
            "count": len(rows), "loose": sum(1 for r in out if not r[1]), "stats": _stats(schema, rows)}
    return meta, out


def _stats(schema: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for f in schema["fields"]:
        s: dict[str, int] = {}
        for r in rows:
            k = r["x"].get(f["id"], {}).get("s") or ("ok" if f["id"] in r["v"] else "empty")
            s[k] = s.get(k, 0) + 1
        s["checked"] = sum(1 for r in rows if f["id"] in r.get("ok", ()))
        out[f["id"]] = s
    return out


def _stamp(sid: int, digest: str, answers: dict[str, Any], layer_digest: str) -> str:
    return src.digest([ENGINE, sid, digest, answers, layer_digest])[:32]


_LIVE = """SELECT v.id, v.material_id, v.n, v.layer_digest, m.answers, s.stamp,
                  ROW_NUMBER() OVER (PARTITION BY v.material_id ORDER BY v.n DESC) AS age
           FROM dl_versions v JOIN dl_materials m ON m.id=v.material_id LEFT JOIN dl_results s ON s.version_id=v.id
           WHERE m.project_id=$1 AND m.revoked_at IS NULL"""


_FORGET = """WITH old AS (SELECT v.id FROM dl_versions v JOIN dl_materials m ON m.id=v.material_id
        WHERE m.project_id=$1 AND v.n < (SELECT MAX(x.n) FROM dl_versions x WHERE x.material_id=v.material_id) - 1),
    res AS (DELETE FROM dl_results WHERE version_id IN (SELECT id FROM old))
    DELETE FROM dl_rows WHERE version_id IN (SELECT id FROM old)"""


async def settle(pool: Any, owner: int, pid: int) -> dict[str, int]:
    """Довести проект до согласованного состояния. Повтор безвреден; обрыв продолжается отсюда же."""
    done = {"materials": 0, "entities": 0, "dropped": 0}
    for _ in range(3):                         # правка во время счёта — ещё один круг
        async with pool.acquire() as conn:
            p = await _project(conn, owner, pid)
            if p["status"] != "active":
                return done
            sc = await _schema(conn, pid, p["schema_id"])
            live = [dict(r) for r in await conn.fetch(f"SELECT * FROM ({_LIVE}) t WHERE age<=2 ORDER BY material_id, n", pid)]
        for v in live:
            v["answers"] = _js(v["answers"])
            v["want"] = _stamp(sc["id"], sc["digest"], v["answers"], v["layer_digest"])
            if v["stamp"] == v["want"]:
                continue
            layer = _js(await pool.fetchval("SELECT layer FROM dl_versions WHERE id=$1", v["id"]))
            if layer is None:
                continue                      # материал отозвали, пока считали
            err, meta, rows = "", {}, []
            try:
                meta, rows = await _cpu(_work, sc["body"], sc["chain"], layer, v["answers"])
            except LabError as e:
                err = str(e)
            except Exception:                 # один странный материал не закрывает доступ ко всему проекту
                # Do not log the traceback: parser exceptions may include document cells.
                log.error("doclab: материал %s не обработан", v["material_id"])
                err = "Материал не удалось обработать. Остальные материалы это не затронуло"
            async with pool.acquire() as conn, conn.transaction():
                await _project(conn, owner, pid, lock=True)
                if not await conn.fetchval("SELECT 1 FROM dl_versions WHERE id=$1", v["id"]):
                    continue
                await conn.execute("DELETE FROM dl_rows WHERE version_id=$1", v["id"])
                await conn.executemany("INSERT INTO dl_rows(version_id, i, key, h, body) VALUES($1,$2,$3,$4,$5::jsonb)", [(v["id"], *r) for r in rows])
                await conn.execute("""INSERT INTO dl_results(version_id, stamp, meta, error, made_at) VALUES($1,$2,$3::jsonb,$4,now())
                                      ON CONFLICT (version_id) DO UPDATE SET stamp=$2, meta=$3::jsonb, error=$4, made_at=now()""",
                                   v["id"], v["want"], _j(meta), err)
            done["materials"] += 1
        async with pool.acquire() as conn, conn.transaction():
            p2 = await _project(conn, owner, pid, lock=True)
            now = {r["id"]: r for r in await conn.fetch(f"SELECT * FROM ({_LIVE}) t WHERE age<=2", pid)}
            fresh = p2["schema_id"] == sc["id"] and {v["id"] for v in live} == set(now) and all(
                now[v["id"]]["stamp"] == _stamp(sc["id"], sc["digest"], _js(now[v["id"]]["answers"]), v["layer_digest"]) for v in live)
            if fresh:
                # Для сравнения «было — стало» хватает двух версий; строки более старых можно посчитать заново.
                await conn.execute(_FORGET, pid)
                made, gone = await _entities(conn, pid, sc)
                done["entities"] += made
                done["dropped"] += gone
                return done
    return done


# Зависимости записи: строки последних версий и те прежние, что от них отличаются.
_DEPS = f"""WITH live AS (SELECT id, material_id, n, age FROM ({_LIVE}) t WHERE age<=2),
     rows AS (SELECT r.key, l.material_id, l.age, l.n, r.version_id, r.i, r.h FROM dl_rows r JOIN live l ON l.id=r.version_id WHERE r.key<>''),
     need AS (SELECT * FROM rows a WHERE a.age=1 OR NOT EXISTS (
                  SELECT 1 FROM rows b WHERE b.age=1 AND b.material_id=a.material_id AND b.key=a.key AND b.h=a.h))"""


async def _entities(conn: Any, pid: int, sc: dict[str, Any]) -> tuple[int, int]:
    """Пересобрать только записи, у которых изменились зависимости."""
    if not any(b["type"] == "compare" for b in sc["chain"]):
        await conn.execute("DELETE FROM dl_entities WHERE project_id=$1", pid)
        return 0, 0
    fields = src.digest([[f["id"], f["type"]] for f in sc["body"]["fields"]])[:12]
    stale = await conn.fetch(f"""{_DEPS}, dep AS (
            SELECT key, md5($2 || string_agg(material_id::text || ':' || age::text || ':' || h, ',' ORDER BY material_id, age, h)) AS dep
            FROM need GROUP BY key HAVING bool_or(age=1))
        SELECT key, d.dep FROM dep d FULL JOIN (SELECT key, dep FROM dl_entities WHERE project_id=$1) e USING (key)
        WHERE d.dep IS DISTINCT FROM e.dep""", pid, fields)
    gone = [r["key"] for r in stale if r["dep"] is None]
    fresh = {r["key"]: r["dep"] for r in stale if r["dep"] is not None}
    keep = "INSERT INTO dl_entity_log(project_id, key, body, materials, schema_id) SELECT project_id, key, body, materials, $3 FROM dl_entities " \
           "WHERE project_id=$1 AND key=ANY($2::text[])"
    if gone:
        await conn.execute(keep, pid, gone, sc["id"])
        await conn.execute("DELETE FROM dl_entities WHERE project_id=$1 AND key=ANY($2::text[])", pid, gone)
    if fresh:
        by: dict[str, list[dict[str, Any]]] = {}
        for r in await conn.fetch(f"{_DEPS} SELECT n.key, n.material_id, n.n, n.version_id, n.i, r.body FROM need n JOIN dl_rows r "
                                  "ON r.version_id=n.version_id AND r.i=n.i WHERE n.key=ANY($2::text[]) ORDER BY n.material_id, n.n, n.i", pid, list(fresh)):
            by.setdefault(r["key"], []).append(_entity_row(r))
        old = {r["key"]: _js(r["body"]) for r in await conn.fetch("SELECT key, body FROM dl_entities WHERE project_id=$1 AND key=ANY($2::text[])", pid, list(fresh))}
        new = await _cpu(lambda: {k: _verdict(sc["body"], rows) for k, rows in by.items()})
        changed = [k for k in old if old[k] != new[k][0]]
        if changed:
            await conn.execute(keep, pid, changed, sc["id"])
        await conn.executemany("""INSERT INTO dl_entities(project_id, key, dep, body, open, materials) VALUES($1,$2,$3,$4::jsonb,$5,$6::bigint[])
            ON CONFLICT (project_id, key) DO UPDATE SET dep=EXCLUDED.dep, open=EXCLUDED.open, materials=EXCLUDED.materials,
                changed_at=CASE WHEN dl_entities.body IS DISTINCT FROM EXCLUDED.body THEN now() ELSE dl_entities.changed_at END, body=EXCLUDED.body""",
                               [(pid, k, fresh[k], _j(b), o, sorted({r["line"] for r in by[k]})) for k, (b, o) in new.items()])
    if gone or fresh:
        await _families(conn, pid)
    return len(fresh), len(gone)


def _entity_row(r: Any) -> dict[str, Any]:
    body = _js(r["body"])
    return {"src": r["version_id"], "line": r["material_id"], "ver": r["n"], "i": r["i"], "row": body, "lv": dict.fromkeys(body.get("ok", ()), "checked")}


def _verdict(schema: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[dict[str, Any], int]:
    e = conflict.entity(schema, rows)
    # Адреса строк в приговор не входят: они меняются от версии к версии, смысл — нет.
    body = {f: {k: v for k, v in x.items() if k != "cells"} for f, x in e.items()}
    return body, sum(1 for x in body.values() if x["kind"] in conflict.OPEN)


async def _families(conn: Any, pid: int) -> None:
    rows = await conn.fetch(f"SELECT r.key, l.material_id, r.body->'v' AS v FROM ({_LIVE}) l JOIN dl_rows r ON r.version_id=l.id WHERE l.age=1 AND r.key<>''", pid)
    tables: dict[int, dict[tuple[str, str], str]] = {}
    for r in rows:
        t = tables.setdefault(r["material_id"], {})
        for f, v in _js(r["v"]).items():
            t[(r["key"], f)] = v
    fam = await _cpu(conflict.families, tables) if len(tables) >= 4 else {}
    await conn.execute("UPDATE dl_projects SET families=$2::jsonb WHERE id=$1", pid, _j({str(a): b for a, b in fam.items() if a != b}))


# ── Чтение ──────────────────────────────────────────────────────────────────

async def list_projects(pool: Any, owner: int) -> list[dict[str, Any]]:
    rows = await pool.fetch("""SELECT p.id, p.title, p.status, p.updated_at,
               (SELECT COUNT(*) FROM dl_materials m WHERE m.project_id=p.id AND m.revoked_at IS NULL) AS materials,
               (SELECT COUNT(*) FROM dl_entities e WHERE e.project_id=p.id) AS entities,
               (SELECT COUNT(*) FROM dl_entities e WHERE e.project_id=p.id AND e.open>0) AS open
           FROM dl_projects p WHERE p.owner_id=$1 ORDER BY p.updated_at DESC LIMIT $2""", owner, MAX_PROJECTS)
    return [{**dict(r), "updated_at": r["updated_at"].isoformat()} for r in rows]


async def state(pool: Any, owner: int, pid: int) -> dict[str, Any]:
    async with pool.acquire() as conn:
        p = await _project(conn, owner, pid)
        sc = await _schema(conn, pid, p["schema_id"])
        ms = [dict(r) for r in await conn.fetch("SELECT id, title, origin, answers, created_at, revoked_at FROM dl_materials WHERE project_id=$1 ORDER BY id", pid)]
        vs = await conn.fetch("SELECT v.id, v.material_id, v.n, v.file_name, v.file_digest, v.created_at, s.meta, s.error, s.version_id AS ready "
                              "FROM dl_versions v JOIN dl_materials m ON m.id=v.material_id LEFT JOIN dl_results s ON s.version_id=v.id "
                              "WHERE m.project_id=$1 ORDER BY v.n DESC", pid)
        total = await conn.fetchrow("SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE open>0) AS open FROM dl_entities WHERE project_id=$1", pid)
    for m in ms:
        mine = [v for v in vs if v["material_id"] == m["id"]]
        m["answers"] = bool(_js(m["answers"]))
        m["revoked"], m["created_at"] = bool(m.pop("revoked_at")), m["created_at"].isoformat()
        m["versions"] = [{"id": v["id"], "n": v["n"], "file": v["file_name"], "digest": v["file_digest"][:12], "at": v["created_at"].isoformat()} for v in mine]
        top = next(iter(mine), None)
        meta = _js(top["meta"]) if top and top["ready"] else None
        m["ready"], m["error"] = bool(meta is not None), (top["error"] or "") if top else ""
        m["copy_of"] = p["families"].get(str(m["id"]))
        if meta:
            m["result"] = {k: meta[k] for k in ("questions", "losses", "blocks", "count", "loose", "stats")}
            m["result"]["accounts"] = [{"what": st.KIND_RU[k], "n": n} for part in meta["parts"] for k, n in part["count"].items() if k != "data"]
            m["result"]["columns"] = [{"field": f, "name": c["name"], "why": c["why"] + ([c["reading"]["why"]] if (c.get("reading") or {}).get("why") else []),
                                       "found": c["col"] is not None} for f, c in meta["parts"][0]["cols"].items()]
    fields = [{k: v for k, v in f.items() if k != "profile"} for f in sc["body"]["fields"]]
    titles = {f["id"]: f["title"] for f in fields}
    return {"id": pid, "title": p["title"], "status": p["status"], "schema_id": sc["id"], "goal": sc["body"]["goal"], "fields": fields,
            "links": [en.iv.text(x, titles) for x in sc["body"]["links"]], "chain": sc["chain"], "unclear": sc["body"].get("unclear", []),
            "missing": sc["body"].get("missing", []), "materials": ms, "total": total["n"], "open": total["open"],
            "compare": any(b["type"] == "compare" for b in sc["chain"]), "personal": blocks.personal(sc["body"])}


async def full_schema(pool: Any, owner: int, pid: int) -> dict[str, Any]:
    async with pool.acquire() as conn:
        p = await _project(conn, owner, pid)
        return await _schema(conn, pid, p["schema_id"])


def _show(schema: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    t = {f["id"]: f["type"] for f in schema["fields"]}
    return {f: {**x, "text": en.human(t[f], x.get("v", ""), x.get("u", "")), "kind_text": conflict.KIND[x["kind"]], "open": x["kind"] in conflict.OPEN}
            for f, x in body.items() if f in t}


def show_row(schema: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for f in schema["fields"]:
        x = row["x"].get(f["id"], {})
        s = x.get("s") or ("ok" if f["id"] in row["v"] else "empty")
        c = {"s": s, "text": en.human(f["type"], row["v"].get(f["id"], ""), x.get("u", ""))}
        if s != "ok":
            c["note"] = en.STATUS[s]
        if x.get("alts"):
            c["alts"] = [en.human(f["type"], a["v"], a["u"]) + (f" — «{a['col']}»" if a.get("col") else "") for a in x["alts"] if a["v"]]
        if s == "suspect":
            c["was"] = en.human(f["type"], x.get("was", ""), x.get("u", ""))
            fix = (row.get("bad") or {}).get("fix")
            if fix and fix["field"] == f["id"]:
                c["fix"] = f"{en.human(f['type'], fix['value'], x.get('u', ''))}: {fix['how']}"
        if s == "ok":
            c["checked"] = f["id"] in row.get("ok", ())
        out[f["id"]] = c
    return out


def _terms(q: str) -> list[str]:
    """Что искать: как написал человек и как это хранится (12 500 — 12500, 04.07.2026 — 2026-07-04)."""
    q = q.strip().lower()
    if not q:
        return []
    alt = [r[0] for t in ("number", "date") for r in en.vl.readings(t, q).values()]
    return ["%" + x.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for x in dict.fromkeys([q, *alt])]


async def records(pool: Any, owner: int, pid: int, *, q: str = "", only_open: bool = False, limit: int = 30, offset: int = 0) -> dict[str, Any]:
    """Результат: сведённые записи, а без сравнения — строки последних версий."""
    limit, offset = max(1, min(100, limit)), max(0, min(10 ** 6, offset))
    async with pool.acquire() as conn:
        p = await _project(conn, owner, pid)
        sc = await _schema(conn, pid, p["schema_id"])
        if any(b["type"] == "compare" for b in sc["chain"]):
            cond = ("project_id=$1 AND (cardinality($2::text[])=0 OR lower(key) LIKE ANY($2) OR EXISTS (SELECT 1 FROM jsonb_each(body) x "
                    "WHERE lower(concat_ws(' ', x.value->>'v', x.value->>'why')) LIKE ANY($2))) AND (NOT $3 OR open>0)")
            args = (pid, _terms(q), only_open)
            total = await conn.fetchval(f"SELECT COUNT(*) FROM dl_entities WHERE {cond}", *args)
            rows = await conn.fetch(f"SELECT key, body, open, cardinality(materials) AS srcs, changed_at FROM dl_entities WHERE {cond} "
                                    "ORDER BY open DESC, project_id, key LIMIT $4 OFFSET $5", *args, limit, offset)
            return {"mode": "entities", "total": total, "items": [{"key": r["key"], "open": r["open"], "sources": r["srcs"], "changed_at": r["changed_at"].isoformat(),
                                                                   "fields": _show(sc["body"], _js(r["body"]))} for r in rows]}
        cond = "l.age=1 AND (cardinality($2::text[])=0 OR EXISTS " \
               "(SELECT 1 FROM jsonb_each_text(r.body->'v') x WHERE lower(x.value) LIKE ANY($2))) AND (NOT $3 OR r.body ? 'bad' OR jsonb_path_exists(r.body, '$.x.* ? (@.s == \"ambiguous\" || @.s == \"unreadable\")'))"
        args = (pid, _terms(q), only_open)
        total = await conn.fetchval(f"SELECT COUNT(*) FROM dl_rows r JOIN ({_LIVE}) l ON l.id=r.version_id WHERE {cond}", *args)
        rows = await conn.fetch(f"SELECT r.version_id, r.i, r.body FROM dl_rows r JOIN ({_LIVE}) l ON l.id=r.version_id WHERE {cond} "
                                "ORDER BY r.version_id, r.i LIMIT $4 OFFSET $5", *args, limit, offset)
        return {"mode": "rows", "total": total, "items": [{"version": r["version_id"], "i": r["i"], "fields": show_row(sc["body"], _js(r["body"]))} for r in rows]}


async def record(pool: Any, owner: int, pid: int, key: str) -> dict[str, Any]:
    """Одна запись: приговор по полям, каждое значение каждого источника, прежние состояния."""
    async with pool.acquire() as conn:
        p = await _project(conn, owner, pid)
        sc = await _schema(conn, pid, p["schema_id"])
        e = await conn.fetchrow("SELECT * FROM dl_entities WHERE project_id=$1 AND key=$2", pid, key)
        if not e:
            raise NotFound("Запись не найдена — возможно, источник изменился")
        rows = await conn.fetch(f"SELECT l.material_id, l.n, l.age, r.version_id, r.i, r.body, m.title FROM ({_LIVE}) l JOIN dl_rows r ON r.version_id=l.id "
                                "JOIN dl_materials m ON m.id=l.material_id WHERE l.age<=2 AND r.key=$2 ORDER BY l.age, l.material_id, r.i LIMIT 60", pid, key)
        log = await conn.fetch("SELECT body, created_at FROM dl_entity_log WHERE project_id=$1 AND key=$2 ORDER BY id DESC LIMIT 20", pid, key)
    fam = p["families"]
    heads = {str(fam.get(str(r["material_id"]), r["material_id"])) for r in rows if r["age"] == 1}
    return {"key": key, "fields": _show(sc["body"], _js(e["body"])), "independent": len(heads),
            "sources": [{"material": r["material_id"], "title": r["title"], "n": r["n"], "old": r["age"] > 1, "version": r["version_id"], "i": r["i"],
                         "copy": str(r["material_id"]) in fam, "fields": show_row(sc["body"], _js(r["body"]))} for r in rows],
            "past": [{"at": x["created_at"].isoformat(), "fields": _show(sc["body"], _js(x["body"]))} for x in log]}


async def _evidence(conn: Any, owner: int, pid: int, version: int) -> dict[str, Any]:
    await _project(conn, owner, pid)
    r = await conn.fetchrow("SELECT v.*, m.title, m.origin, s.meta FROM dl_versions v JOIN dl_materials m ON m.id=v.material_id JOIN dl_results s ON s.version_id=v.id "
                            "WHERE v.id=$1 AND m.project_id=$2 AND m.revoked_at IS NULL", version, pid)
    if not r:
        raise NotFound("Источник недоступен: материал удалён или разрешение отозвано")
    return {**dict(r), "layer": _js(r["layer"]), "meta": _js(r["meta"])}


def proof_with_norm(schema: dict[str, Any], layer: src.Layer, meta: dict[str, Any], row: dict[str, Any], fid: str,
                    digest: str | None = None) -> dict[str, Any]:
    """Доказательство хранит значение ДО нормализации и её шаги отдельно."""
    steps = row.get("n", {}).get(fid, [])
    if steps:
        x = {k: v for k, v in row["x"].items() if k != fid or v.get("s") != "unreadable"}
        row = {**row, "v": {**row["v"], fid: steps[0]["from"]}, "x": x}
    p = en.proof_of(schema, layer, meta, row, fid, digest)
    p["steps"] = steps
    return p


async def show_proof(pool: Any, owner: int, pid: int, version: int, i: int, fid: str) -> dict[str, Any]:
    async with pool.acquire() as conn:
        ev = await _evidence(conn, owner, pid, version)
        p = await _project(conn, owner, pid)
        sc = await _schema(conn, pid, p["schema_id"])
        r = await conn.fetchval("SELECT body FROM dl_rows WHERE version_id=$1 AND i=$2", version, i)
    if r is None or not any(f["id"] == fid for f in sc["body"]["fields"]):
        raise NotFound("Значение не найдено — обновите экран")
    row = _js(r)

    def work() -> dict[str, Any]:
        pr = proof_with_norm(sc["body"], ev["layer"], ev["meta"], row, fid)
        if not pr["at"]:
            return {"proof": pr, "fragment": None, "checked": "", "cell": show_row(sc["body"], row)[fid]}
        return {"proof": pr, "fragment": src.fragment(ev["layer"], pr["at"]), "checked": proof.check(ev["layer"], pr), "cell": show_row(sc["body"], row)[fid]}
    out = await _cpu(work)
    pr = out["proof"]
    titles = {f["id"]: f["title"] for f in sc["body"]["fields"]}
    out["material"] = {"title": ev["title"], "n": ev["n"], "origin": ORIGIN[ev["origin"]], "at": ev["created_at"].isoformat(), "file": ev["file_digest"][:16]}
    out["value"] = en.human(pr["type"], pr["v"], pr["u"])
    out["level_text"] = en.LEVEL.get(pr["level"], "")
    out["reading_text"] = en.vl.READING_RU.get(pr["reading"], "")
    out["steps_text"] = [f"{blocks.NORMS[s['how']]}: «{s['from']}» → «{s['to']}»" for s in pr["steps"]]
    out["links"] = [en.iv.text(dict(zip(("op", "a", "b", "c"), x)), titles) for x in (row.get("bad") or {}).get("links", []) if fid in x[1:]]
    return out


async def try_twin(pool: Any, owner: int, pid: int, mid: int | None = None) -> dict[str, Any]:
    async with pool.acquire() as conn:
        p = await _project(conn, owner, pid)
        sc = await _schema(conn, pid, p["schema_id"])
        r = await conn.fetchrow("SELECT v.layer, m.answers, m.title FROM dl_versions v JOIN dl_materials m ON m.id=v.material_id WHERE m.project_id=$1 "
                                "AND m.revoked_at IS NULL AND ($2::bigint IS NULL OR m.id=$2) ORDER BY m.id, v.n DESC LIMIT 1", pid, mid)
    if not r:
        raise LabError("В проекте нет материалов — добавьте образец")

    def work() -> dict[str, Any]:
        layer, ans = _js(r["layer"]), _js(r["answers"])
        return twin.explore(sc["body"], layer, en.run(sc["body"], layer, ans))
    return {**await _cpu(work), "material": r["title"]}


async def export(pool: Any, owner: int, pid: int, fmt: str = "") -> tuple[bytes, str, str]:
    """Файл результата. Нерешённое выгружается пустым с причиной, а не выбранным наугад."""
    async with pool.acquire() as conn:
        p = await _project(conn, owner, pid)
        sc = await _schema(conn, pid, p["schema_id"])
        chain = sc["chain"]
        ex = next((b for b in chain if b["type"] == "export"), {"format": "xlsx", "personal": False})
        fmt = fmt if fmt in blocks.FORMATS else ex["format"]
        hide = set() if ex["personal"] else set(blocks.personal(sc["body"]))
        fields = [f for f in sc["body"]["fields"] if f["id"] not in hide]
        merged = any(b["type"] == "compare" for b in chain)
        ents = await conn.fetch("SELECT key, body FROM dl_entities WHERE project_id=$1 ORDER BY key", pid) if merged else []
        rows = await conn.fetch(f"SELECT l.material_id, r.version_id, r.i, r.key, r.body, m.title, l.n FROM ({_LIVE}) l JOIN dl_rows r ON r.version_id=l.id "
                                "JOIN dl_materials m ON m.id=l.material_id WHERE l.age=1 ORDER BY r.version_id, r.i", pid)
        layers, metas = {}, {}
        if fmt == "json":
            for vid in {r["version_id"] for r in rows}:
                ev = await _evidence(conn, owner, pid, vid)
                layers[vid], metas[vid] = ev["layer"], ev["meta"]

    def work() -> tuple[bytes, str]:
        head = [f["title"] for f in fields] + ["Источник", "Замечания"]
        by_key: dict[str, list[Any]] = {}
        for r in rows:
            by_key.setdefault(r["key"], []).append(r)
        table = []
        full: list[dict[str, Any]] = []
        for e in ents:
            b = _js(e["body"])
            notes = [f"{f['title']}: {conflict.KIND[b[f['id']]['kind']]}, {b[f['id']]['why']}" for f in fields if b[f["id"]]["kind"] in conflict.OPEN]
            table.append([_plain(f, b[f["id"]]) for f in fields] + ["; ".join(dict.fromkeys(r["title"] for r in by_key.get(e["key"], []))), "; ".join(notes)])
        for r in rows:
            row = _js(r["body"])
            if not merged or not r["key"]:
                sh = show_row(sc["body"], row)
                notes = [f"{f['title']}: {sh[f['id']]['note']}" for f in fields if sh[f["id"]]["s"] in ("ambiguous", "unreadable", "suspect")]
                table.append([_plain(f, {"kind": "", "v": row["v"].get(f["id"], ""), "u": row["x"].get(f["id"], {}).get("u", "")}) for f in fields] + [r["title"], "; ".join(notes)])
            if fmt == "json":
                full.append({"source": r["title"], "version": r["n"], "key": r["key"], "values": {f["id"]: {k: v for k, v in proof_with_norm(
                    sc["body"], layers[r["version_id"]], metas[r["version_id"]], row, f["id"], digests[r["version_id"]]).items() if k != "field"} for f in fields}})
        doc = {"fields": [{k: f[k] for k in ("id", "title", "type", "key")} for f in fields],
               "entities": [{"key": e["key"], "fields": {k: v for k, v in _js(e["body"]).items() if k not in hide}} for e in ents], "rows": full,
               "hidden_personal": sorted(f["title"] for f in sc["body"]["fields"] if f["id"] in hide)}
        return blocks.export(fmt, head, table, doc)
    digests = {vid: await _cpu(src.digest, x) for vid, x in layers.items()}
    data, ctype = await _cpu(work)
    return data, ctype, f"parser-{pid}.{fmt}"


def _plain(f: dict[str, Any], x: dict[str, Any]) -> str:
    """Значение для таблицы: число без пробелов, дата ДД.ММ.ГГГГ, единица рядом."""
    if x["kind"] in conflict.OPEN or not x.get("v"):
        return ""
    if f["type"] in en.vl.NUMERIC:
        return x["v"] + (f" {x['u']}" if x.get("u") else "")
    return en.human(f["type"], x["v"])
