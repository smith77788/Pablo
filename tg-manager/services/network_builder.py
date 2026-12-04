"""Mass Network Builder — templates and topology for channel/bot networks.

Manages network templates, topology visualization, and batch creation
of interconnected channels, groups, and bots.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import asyncpg

log = logging.getLogger(__name__)


async def init_network_tables(pool: asyncpg.Pool) -> None:
    """Create network builder tables."""
    await pool.execute('''
        CREATE TABLE IF NOT EXISTS network_templates (
            id SERIAL PRIMARY KEY,
            owner_id BIGINT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            template_type TEXT NOT NULL DEFAULT 'channel_group',
            nodes JSONB NOT NULL DEFAULT '[]',
            edges JSONB NOT NULL DEFAULT '[]',
            settings JSONB DEFAULT '{}',
            is_active BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            updated_at TIMESTAMPTZ DEFAULT NOW()
        );
    ''')
    await pool.execute('''
        CREATE TABLE IF NOT EXISTS network_instances (
            id SERIAL PRIMARY KEY,
            owner_id BIGINT NOT NULL,
            template_id INTEGER REFERENCES network_templates(id),
            name TEXT NOT NULL,
            status TEXT DEFAULT 'draft',
            nodes JSONB NOT NULL DEFAULT '[]',
            edges JSONB NOT NULL DEFAULT '[]',
            stats JSONB DEFAULT '{}',
            created_at TIMESTAMPTZ DEFAULT NOW(),
            launched_at TIMESTAMPTZ
        );
    ''')
    await pool.execute('''
        CREATE TABLE IF NOT EXISTS network_nodes (
            id SERIAL PRIMARY KEY,
            instance_id INTEGER REFERENCES network_instances(id) ON DELETE CASCADE,
            node_type TEXT NOT NULL,
            ref_id BIGINT,
            label TEXT,
            config JSONB DEFAULT '{}',
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMPTZ DEFAULT NOW()
        );
    ''')
    await pool.execute('''
        CREATE TABLE IF NOT EXISTS network_edges (
            id SERIAL PRIMARY KEY,
            instance_id INTEGER REFERENCES network_instances(id) ON DELETE CASCADE,
            source_node_id INTEGER REFERENCES network_nodes(id),
            target_node_id INTEGER REFERENCES network_nodes(id),
            edge_type TEXT NOT NULL DEFAULT 'admin',
            config JSONB DEFAULT '{}',
            created_at TIMESTAMPTZ DEFAULT NOW()
        );
    ''')
    log.info("Network builder tables initialized")


@dataclass
class NetworkNode:
    node_type: str  # channel, group, bot
    label: str
    ref_id: Optional[int] = None
    config: dict = field(default_factory=dict)


@dataclass
class NetworkEdge:
    source_idx: int
    target_idx: int
    edge_type: str = "admin"
    config: dict = field(default_factory=dict)


async def create_template(pool: asyncpg.Pool, owner_id: int, name: str,
                          description: str = "", template_type: str = "channel_group",
                          nodes: list = None, edges: list = None) -> dict:
    """Create a network template."""
    try:
        row = await pool.fetchrow(
            '''INSERT INTO network_templates (owner_id, name, description, template_type, nodes, edges)
               VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb)
               RETURNING id''',
            owner_id, name, description, template_type,
            json.dumps(nodes or []), json.dumps(edges or []))
        return {'ok': True, 'id': row['id']}
    except Exception as e:
        # Текст исключения базы владельцу не показываем: ответ уходит на
        # экран «Схемы и экземпляры» как есть, а владелец читает по-русски.
        log.warning("create_template error: %s", e)
        return {'ok': False, 'error': 'Не удалось создать схему — повторите позже'}


async def get_templates(pool: asyncpg.Pool, owner_id: int) -> list:
    """Get all network templates."""
    try:
        rows = await pool.fetch(
            'SELECT * FROM network_templates WHERE owner_id = $1 ORDER BY name',
            owner_id)
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("get_templates error: %s", e)
        return []


async def delete_template(pool: asyncpg.Pool, owner_id: int, template_id: int) -> dict:
    """Delete a network template."""
    try:
        await pool.execute(
            'DELETE FROM network_templates WHERE id = $1 AND owner_id = $2',
            template_id, owner_id)
        return {'ok': True}
    except Exception as e:
        log.warning("delete_template error: %s", e)
        return {'ok': False, 'error': 'Не удалось удалить схему — повторите позже'}


async def create_instance(pool: asyncpg.Pool, owner_id: int, template_id: int,
                          name: str) -> dict:
    """Create a network instance from template."""
    try:
        template = await pool.fetchrow(
            'SELECT * FROM network_templates WHERE id = $1 AND owner_id = $2',
            template_id, owner_id)
        if not template:
            return {'ok': False, 'error': 'Схема не найдена'}

        row = await pool.fetchrow(
            '''INSERT INTO network_instances (owner_id, template_id, name, nodes, edges)
               VALUES ($1, $2, $3, $4::jsonb, $5::jsonb)
               RETURNING id''',
            owner_id, template_id, name,
            template['nodes'], template['edges'])
        return {'ok': True, 'id': row['id']}
    except Exception as e:
        log.warning("create_instance error: %s", e)
        return {'ok': False,
                'error': 'Не удалось создать экземпляр — повторите позже'}


async def get_instances(pool: asyncpg.Pool, owner_id: int) -> list:
    """Get all network instances."""
    try:
        rows = await pool.fetch(
            '''SELECT ni.*, nt.name as template_name
               FROM network_instances ni
               LEFT JOIN network_templates nt ON nt.id = ni.template_id
               WHERE ni.owner_id = $1
               ORDER BY ni.created_at DESC''',
            owner_id)
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("get_instances error: %s", e)
        return []


async def get_instance_detail(pool: asyncpg.Pool, owner_id: int,
                              instance_id: int) -> Optional[dict]:
    """Get network instance with nodes and edges."""
    try:
        instance = await pool.fetchrow(
            'SELECT * FROM network_instances WHERE id = $1 AND owner_id = $2',
            instance_id, owner_id)
        if not instance:
            return None
        nodes = await pool.fetch(
            'SELECT * FROM network_nodes WHERE instance_id = $1 ORDER BY created_at',
            instance_id)
        edges = await pool.fetch(
            'SELECT * FROM network_edges WHERE instance_id = $1',
            instance_id)
        return {
            'instance': dict(instance),
            'nodes': [dict(n) for n in nodes],
            'edges': [dict(e) for e in edges],
        }
    except Exception as e:
        log.warning("get_instance_detail error: %s", e)
        return None


def project_pilot_enabled(owner_id: int) -> bool:
    allowed = os.getenv("INFRAGRAM_PROJECT_PILOT_IDS", "").split(",")
    return str(owner_id) in {value.strip() for value in allowed}


def deployment_topology_digest(detail: dict) -> str:
    nodes = sorted((n["id"], n["node_type"], n["label"], n["ref_id"]) for n in detail["nodes"])
    edges = sorted((e["id"], e["source_node_id"], e["target_node_id"], e["edge_type"])
                   for e in detail["edges"])
    return hashlib.sha256(json.dumps([nodes, edges], ensure_ascii=False).encode()).hexdigest()


# Записать неопределённость ДО запроса, который Telegram не умеет повторять
# идемпотентно. Отметка принадлежит узлу, а не отдельному номеру операции.
_CREATION_INTENT = "creation_unconfirmed"
_CREATION_TYPE = {"channel": "channel", "group": "group", "chat": "group"}


async def reserve_network_creation(pool, owner: int, project: int, node: int,
                                   operation: int, account: int) -> bool:
    return bool(await pool.fetchval(
        """UPDATE network_nodes n SET status='creation_unconfirmed',
                config=COALESCE(n.config,'{}'::jsonb) ||
                       jsonb_build_object('creation_operation',$4::bigint,
                                          'creation_account',$5::bigint)
             FROM network_instances p
            WHERE p.id=$2 AND p.owner_id=$1 AND n.instance_id=p.id AND n.id=$3
              AND n.ref_id IS NULL AND n.status IS DISTINCT FROM 'creation_unconfirmed'
              AND n.node_type IN ('channel','group','chat')
            RETURNING n.id""", owner, project, node, operation, account))


async def clear_refused_network_creation(pool, owner: int, project: int,
                                         node: int, operation: int) -> None:
    """Только явный отказ Telegram, никогда не потерянный ответ или таймаут."""
    await pool.execute(
        """UPDATE network_nodes n SET status='pending',
                  config=n.config - 'creation_operation' - 'creation_account'
             FROM network_instances p
            WHERE p.id=$2 AND p.owner_id=$1 AND n.instance_id=p.id AND n.id=$3
              AND n.ref_id IS NULL AND n.status='creation_unconfirmed'
              AND n.config->>'creation_operation'=$4""", owner, project, node, str(operation))


_CREATION_CATALOG_RULE = """m.is_creator IS TRUE AND m.tg_blocked_at IS NULL
    AND m.tg_replaced_by IS NULL AND (CASE WHEN $4='channel' THEN m.type='channel'
      ELSE m.type IN ('group','supergroup','megagroup','chat','gigagroup') END)"""


async def network_creation_candidates(pool, owner: int, project: int, node: int, search: str) -> dict | None:
    target = await pool.fetchrow(
        """SELECT n.node_type,n.config->>'creation_account' AS account
             FROM network_nodes n JOIN network_instances p ON p.id=n.instance_id
            WHERE p.owner_id=$1 AND p.id=$2 AND n.id=$3
              AND n.ref_id IS NULL AND n.status='creation_unconfirmed'""",
        owner, project, node,
    )
    if not target or not target["account"] or target["node_type"] not in _CREATION_TYPE:
        return None
    rows = await pool.fetch(
        f"""SELECT m.channel_id::text AS id,m.title,m.username
              FROM managed_channels m
             WHERE m.owner_id=$1 AND m.acc_id::text=$3 AND {_CREATION_CATALOG_RULE}
               AND NOT EXISTS (SELECT 1 FROM network_nodes n WHERE n.instance_id=$2 AND n.ref_id=m.channel_id)
               AND ($5='' OR strpos(lower(m.title),lower($5))>0
                    OR strpos(lower(COALESCE(m.username,'')),lower($5))>0 OR m.channel_id::text=$5)
             ORDER BY m.added_at DESC NULLS LAST,m.channel_id DESC LIMIT 31""",
        owner, project, target["account"], _CREATION_TYPE[target["node_type"]], search,
    )
    return {"items": [dict(row) for row in rows[:30]], "more": len(rows) > 30}


async def reconcile_network_creation(pool, owner: int, project: int,
                                     node_id: int, resource: int) -> dict:
    """Подтверждение владельцем конкретного ресурса со сверенным создателем."""
    from services import op_status

    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SET LOCAL lock_timeout = '3s'")
        await conn.execute("LOCK TABLE operation_queue IN SHARE ROW EXCLUSIVE MODE")
        if not await conn.fetchval(
            "SELECT id FROM network_instances WHERE id=$1 AND owner_id=$2 FOR UPDATE",
            project, owner,
        ):
            return {"ok": False, "status": 404, "error": "Сеть не найдена"}
        node = await conn.fetchrow(
            """SELECT node_type,ref_id,status,
                      config->>'creation_account' AS account
                 FROM network_nodes WHERE id=$1 AND instance_id=$2 FOR UPDATE""",
            node_id, project,
        )
        if not node:
            return {"ok": False, "status": 404, "error": "Узел не найден"}
        if node["ref_id"] == resource:
            return {"ok": True, "resource_id": str(resource)}
        if node["status"] != _CREATION_INTENT or node["ref_id"]:
            return {"ok": False, "status": 409, "error": "Узел не ожидает сверки"}
        if await conn.fetchval(
            """SELECT 1 FROM operation_queue WHERE owner_id=$1 AND op_type='deploy_network'
                 AND params->>'instance_id'=$2 AND status=ANY($3::text[])""",
            owner, str(project), sorted(op_status.IN_FLIGHT),
        ):
            return {"ok": False, "status": 409, "error": "Сначала завершите развёртывание проекта"}
        account = node["account"]
        kind = _CREATION_TYPE.get(node["node_type"])
        if not account or not kind or not await conn.fetchval(
            f"""SELECT m.channel_id FROM managed_channels m
                WHERE m.owner_id=$1 AND m.channel_id=$2 AND m.acc_id::text=$3
                  AND {_CREATION_CATALOG_RULE}
                FOR SHARE""", owner, resource, account, kind,
        ):
            return {"ok": False, "status": 404,
                    "error": "Каталог не подтверждает, что этот ресурс создан исполнителем. Сверьте свои ресурсы в Telegram."}
        if await conn.fetchval(
            "SELECT 1 FROM network_nodes WHERE instance_id=$1 AND ref_id=$2 AND id<>$3 LIMIT 1",
            project, resource, node_id,
        ):
            return {"ok": False, "status": 409, "error": "Ресурс уже привязан к другому узлу этой схемы"}
        await conn.execute(
            """UPDATE network_nodes SET ref_id=$1,status='created',
                      config=config - 'creation_operation' - 'creation_account'
               WHERE id=$2 AND instance_id=$3""", resource, node_id, project,
        )
        await _record_topology_change(conn, owner, project, "project_node_reconcile",
                                      f"node:{node_id} {node['node_type']}:{resource}")
    return {"ok": True, "resource_id": str(resource)}


async def deployment_account(pool, owner_id: int, account_id: int):
    return await pool.fetchrow(
        """SELECT id, COALESCE(NULLIF(first_name,''), NULLIF(username,''), id::text) AS label
             FROM tg_accounts WHERE owner_id=$1 AND id=$2 AND is_active
               AND NULLIF(session_str,'') IS NOT NULL""",
        owner_id, account_id,
    )


async def project_publish_channels(
    pool, owner_id: int, instance_id: int, channel_id: int | None = None
) -> list[dict]:
    """Каналы из проекта, которыми владелец управляет в Infragram."""
    rows = await pool.fetch(
        """SELECT DISTINCT mc.channel_id, mc.title, mc.username
             FROM network_instances ni
             JOIN network_nodes nn ON nn.instance_id=ni.id
             JOIN managed_channels mc ON mc.channel_id=nn.ref_id AND mc.owner_id=ni.owner_id
            WHERE ni.id=$1 AND ni.owner_id=$2 AND nn.node_type='channel'
              AND (mc.type='channel' OR mc.type IS NULL)
              AND ($3::bigint IS NULL OR mc.channel_id=$3)
            ORDER BY mc.channel_id""",
        instance_id, owner_id, channel_id,
    )
    return [dict(row) for row in rows]


async def project_publish_scope_was_detached(
    pool, owner_id: int, project_id: int, channel_ids: list[int], op_id: int,
    *, since: str | None = None,
) -> bool:
    """Проверяет отвязку подтверждённых каналов после постановки публикации."""
    cutoff = None
    if since is not None:
        try:
            cutoff = datetime.fromisoformat(since)
        except (TypeError, ValueError):
            return True
        if cutoff.tzinfo is None:
            return True
    scope_is_current = await pool.fetchval(
        """SELECT EXISTS (
               SELECT 1 FROM operation_queue q
                WHERE q.id=$2 AND q.owner_id=$1 AND q.op_type IN ('mass_publish','quick_post')
                  AND q.params->>'project_id'=$3 AND NOT EXISTS (
                      SELECT 1 FROM resource_selection_invalidations i
                       WHERE i.owner_id=$1 AND i.scope=ANY($4::text[])
                         AND i.changed_at >= LEAST($5::timestamptz, q.created_at))
           )""",
        owner_id, op_id, str(project_id),
        [f"project:{project_id} channel:{channel_id}" for channel_id in channel_ids], cutoff,
    )
    return not scope_is_current


# Выбираются только ресурсы каталога владельца. Имена таблиц и столбцов
# заданы здесь, пользовательский ввод передаётся параметрами.
_PROJECT_GROUPS = "('group','supergroup','megagroup','chat','gigagroup')"
PROJECT_RESOURCES = {
    "account": ("tg_accounts", "id", "owner_id", "first_name", "TRUE"),
    "bot": ("managed_bots", "bot_id", "added_by", "first_name", "deleted_at IS NULL"),
    "channel": ("managed_channels", "channel_id", "owner_id", "title",
                "(type IS NULL OR type='channel')"),
    "group": ("managed_channels", "channel_id", "owner_id", "title", f"type IN {_PROJECT_GROUPS}"),
}


def project_operation_keys(prefix: str) -> str:
    """Общее определение принадлежности операции для журнала и обзора."""
    return (f"{prefix}params->>'project_id', CASE WHEN {prefix}op_type='deploy_network' "
            f"THEN {prefix}params->>'instance_id' END")


async def project_overview(pool, owner_id: int, *, limit: int):
    from services import op_status

    # Имена таблиц и условия доступны только из реестра каталога.
    available = _resource_checks()
    rows = await pool.fetch(
        f"""WITH projects AS (
              SELECT id, name, created_at FROM network_instances WHERE owner_id=$1
            ), resources AS (
              SELECT n.instance_id, count(*) AS node_count,
                     count(*) FILTER (WHERE n.ref_id IS NOT NULL AND NOT (
                       CASE (CASE WHEN n.node_type='chat' THEN 'group' ELSE n.node_type END)
                         {available} ELSE TRUE END
                     )) AS unavailable
              FROM network_nodes n JOIN projects p ON p.id=n.instance_id
              GROUP BY n.instance_id
            ), activity AS (
              SELECT p.id, count(*) FILTER (WHERE oq.status=ANY($2::text[])) AS in_flight,
                     count(*) FILTER (WHERE oq.status=ANY($3::text[])) AS failed,
                     max(oq.id) FILTER (WHERE oq.status=ANY($3::text[])) AS issue_id
              FROM operation_queue oq
              CROSS JOIN LATERAL (
                SELECT DISTINCT unnest(ARRAY[{project_operation_keys('oq.')}]) AS project_id
              ) scope
              JOIN projects p ON p.id::text=scope.project_id
              WHERE oq.owner_id=$1 AND (
                oq.status=ANY($2::text[]) OR (oq.status=ANY($3::text[]) AND
                  COALESCE(oq.finished_at,oq.created_at) >= NOW()-INTERVAL '7 days'))
              GROUP BY p.id
            )
            SELECT p.id, p.name, COALESCE(r.node_count,0) AS node_count,
                   COALESCE(r.unavailable,0) AS unavailable,
                   COALESCE(a.in_flight,0) AS in_flight,
                   COALESCE(a.failed,0) AS failed, a.issue_id::text AS issue_id,
                   count(*) OVER () AS total
            FROM projects p LEFT JOIN resources r ON r.instance_id=p.id
            LEFT JOIN activity a ON a.id=p.id
            ORDER BY (COALESCE(a.failed,0) + COALESCE(r.unavailable,0) > 0) DESC,
                     p.created_at DESC, p.id DESC LIMIT $4""",
        owner_id, sorted(op_status.IN_FLIGHT), sorted(op_status.UNFINISHED), limit,
    )
    return [dict(row) for row in rows]


async def project_catalog(pool, owner_id, project_id, kind, search, offset, limit, unlinked):
    table, key, owner, title, eligible = PROJECT_RESOURCES[kind]
    rows = await pool.fetch(
        f"""WITH project AS MATERIALIZED (
              SELECT id FROM network_instances WHERE id=$2 AND owner_id=$1
            ), linked AS (
              SELECT DISTINCT n.ref_id FROM project p JOIN network_nodes n ON n.instance_id=p.id
              WHERE n.ref_id IS NOT NULL AND (n.node_type=$3 OR ($3='group' AND n.node_type='chat'))
            ), matching AS MATERIALIZED (
              SELECT r.{key} AS id,
                     COALESCE(NULLIF(r.{title},''), NULLIF(r.username,''), r.{key}::text) AS label,
                     COALESCE(r.username,'') AS username
              FROM {table} r CROSS JOIN project p
              WHERE r.{owner}=$1 AND ({eligible})
                AND (NOT $7 OR NOT EXISTS (SELECT 1 FROM linked WHERE ref_id=r.{key}))
                AND ($4='' OR strpos(lower(COALESCE(r.{title},'')),lower($4))>0
                     OR (ltrim($4,'@')<>'' AND strpos(lower(COALESCE(r.username,'')),lower(ltrim($4,'@')))>0)
                     OR strpos(r.{key}::text,$4)>0)
            ), page AS (
              SELECT * FROM matching ORDER BY id LIMIT $5 OFFSET $6
            )
            SELECT t.total,p.id::text AS id,p.label,p.username FROM project
            CROSS JOIN (SELECT count(*) AS total FROM matching) t LEFT JOIN page p ON true
            ORDER BY p.id""",
        owner_id, project_id, kind, search, limit, offset, unlinked,
    )
    if not rows:
        return None
    items = [{k: row[k] for k in ("id", "label", "username")} for row in rows if row["id"] is not None]
    return items, int(rows[0]["total"])


def _resource_checks() -> str:
    # Table names and predicates are all trusted constants, not request fields.
    return " ".join(
        f"WHEN '{kind}' THEN EXISTS (SELECT 1 FROM {table} r "
        f"WHERE r.{owner}=$1 AND r.{key}=n.ref_id AND ({eligible}))"
        for kind, (table, key, owner, _, eligible) in PROJECT_RESOURCES.items()
    )


async def project_detail(pool, owner_id: int, project_id: int) -> dict | None:
    """One owner-scoped snapshot for the project card, including its evidence."""
    from services import op_status
    from services.infra_hub import ACTION_RU

    rows = await pool.fetch(
        f"""WITH project AS MATERIALIZED (
              SELECT id,name,status,COALESCE(description,'') AS description
              FROM network_instances WHERE owner_id=$1 AND id=$2
            ), nodes AS MATERIALIZED (
              SELECT n.id,n.node_type,n.label,n.ref_id,n.created_at,
                     CASE WHEN n.ref_id IS NOT NULL THEN
                       CASE (CASE WHEN n.node_type='chat' THEN 'group' ELSE n.node_type END)
                         {_resource_checks()} END
                     END AS available
              FROM project p JOIN network_nodes n ON n.instance_id=p.id
            ), edges AS (
              SELECT e.id,e.source_node_id,e.target_node_id,e.edge_type,
                     COALESCE(NULLIF(src.label,''),src.node_type,'#') AS from_label,
                     COALESCE(NULLIF(dst.label,''),dst.node_type,'#') AS to_label,
                     src.id IS NOT NULL AND dst.id IS NOT NULL AS valid
              FROM project p JOIN network_edges e ON e.instance_id=p.id
              LEFT JOIN nodes src ON src.id=e.source_node_id
              LEFT JOIN nodes dst ON dst.id=e.target_node_id
            ), history AS (
              SELECT a.id,a.action,a.target,a.operation_id,a.occurred_at
              FROM project p JOIN operation_audit a ON a.owner_id=$1
              WHERE a.result='success' AND (
                  a.action IN ('project_node_add','project_node_detach','project_node_reconcile','project_edge_add','project_edge_remove')
                      AND a.target LIKE $3
                  OR a.action='restriction_cleanup_detach' AND a.target LIKE $4
              )
              ORDER BY a.occurred_at DESC NULLS LAST,a.id DESC LIMIT 30
            ), active_launch AS (
              SELECT oq.id, oq.status
              FROM project p JOIN operation_queue oq ON oq.owner_id=$1
                   AND oq.op_type='deploy_network' AND oq.params->>'instance_id'=p.id::text
              WHERE oq.status=ANY($5::text[])
              ORDER BY oq.id DESC LIMIT 1
            ), detail AS (
              SELECT 0 AS section,id::bigint,status AS kind,name AS label,
                     NULL::bigint AS ref_a,NULL::bigint AS ref_b,NULL::boolean AS flag,
                     NULL::timestamptz AS happened_at,description AS detail_a,NULL::text AS detail_b
              FROM project
              UNION ALL
              SELECT 1,id,node_type,label,ref_id,NULL,available,created_at,NULL,NULL FROM nodes
              UNION ALL
              SELECT 2,id,edge_type,NULL,source_node_id,target_node_id,valid,NULL,from_label,to_label FROM edges
              UNION ALL
              SELECT 3,id,action,target,operation_id,NULL,NULL,occurred_at,NULL,NULL FROM history
              UNION ALL
              SELECT 4,id,status,NULL,NULL,NULL,NULL,NULL,NULL,NULL FROM active_launch
            )
            SELECT * FROM detail ORDER BY section,
                CASE WHEN section=1 THEN happened_at END ASC NULLS LAST,
                CASE WHEN section=3 THEN happened_at END DESC NULLS LAST,
                CASE WHEN section=3 THEN -id ELSE id END""",
        owner_id, project_id, f"project:{project_id} %", f"% project:{project_id}", sorted(op_status.IN_FLIGHT),
    )
    if not rows:
        return None
    # The typed row stream avoids serializing the graph to JSON in SQL only
    # to parse and serialize it again in the HTTP process.
    project = rows[0]
    out = {"id": project["id"], "name": project["label"], "status": project["kind"],
           "description": project["detail_a"], "nodes": [], "edges": [],
           "unresolved_edges": 0, "topology_history": []}
    for row in rows[1:]:
        section, rid, kind, label, a, b, flag, when, da, db = row
        if section == 1:
            node = {"id": rid, "type": kind, "label": label or "",
                    "object_id": a, "object_id_text": str(a) if a is not None else None}
            if flag is not None:
                node["resource_available"] = flag
            out["nodes"].append(node)
        elif section == 2:
            if flag:
                out["edges"].append({"id": rid, "type": kind, "from_id": a, "to_id": b,
                                     "from_label": da, "to_label": db})
            else:
                out["unresolved_edges"] += 1
        elif section == 4:
            out["active_launch"] = {"id": str(rid), "status": kind}
        else:
            out["topology_history"].append({"label": ACTION_RU[kind], "target": label,
                                            "operation_id": str(a) if a is not None else None,
                                            "occurred_at": when.isoformat() if when else None})
    return out


async def _record_topology_change(conn, owner_id, project_id, action, target):
    from database.db import record_manual_action

    await record_manual_action(
        conn, owner_id, action, target=f"project:{project_id} {target}", require_audit=True,
    )


async def add_project_node(pool, instance_id: int, node_type: str, label: str,
                   ref_id: int | None = None, *, owner_id: int) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval(
            "SELECT id FROM network_instances WHERE id=$1 AND owner_id=$2 FOR UPDATE",
            instance_id, owner_id,
        ):
            return {"ok": False, "status": 404, "error": "Сеть не найдена"}
        if ref_id is not None:
            table, key, owner, _, eligible = PROJECT_RESOURCES[node_type]
            if not await conn.fetchval(
                f"SELECT {key} FROM {table} WHERE {owner}=$1 AND {key}=$2 AND ({eligible}) FOR SHARE",
                owner_id, ref_id,
            ):
                return {"ok": False, "status": 404, "error": "Ресурс отсутствует в каталоге"}
            existing = await conn.fetchval(
                """SELECT id FROM network_nodes WHERE instance_id=$1 AND node_type=$2 AND ref_id=$3
                   ORDER BY id LIMIT 1""", instance_id, node_type, ref_id)
            if existing is not None:
                return {"ok": True, "id": existing, "already_linked": True}
        node_id = await conn.fetchval(
            """INSERT INTO network_nodes(instance_id,node_type,label,ref_id)
               VALUES($1,$2,$3,$4) RETURNING id""", instance_id, node_type, label, ref_id)
        resource = f" {node_type}:{ref_id}" if ref_id is not None else ""
        await _record_topology_change(conn, owner_id, instance_id, "project_node_add", f"node:{node_id}{resource}")
    return {"ok": True, "id": node_id}


async def add_project_edge(pool, instance_id: int, source_node_id: int, target_node_id: int,
                   edge_type: str = "admin", *, owner_id: int) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval(
            "SELECT id FROM network_instances WHERE id=$1 AND owner_id=$2 FOR UPDATE",
            instance_id, owner_id,
        ):
            return {"ok": False, "status": 404, "error": "Сеть не найдена"}
        if await conn.fetchval(
            "SELECT count(*) FROM network_nodes WHERE instance_id=$1 AND id=ANY($2::int[])",
            instance_id, [source_node_id, target_node_id],
        ) != 2:
            return {"ok": False, "status": 404, "error": "Оба узла должны принадлежать этой сети"}
        edge_id = await conn.fetchval(
            """SELECT id FROM network_edges WHERE instance_id=$1 AND source_node_id=$2
               AND target_node_id=$3 AND edge_type=$4 ORDER BY id LIMIT 1""",
            instance_id, source_node_id, target_node_id, edge_type)
        if edge_id is not None:
            return {"ok": True, "id": edge_id, "already_linked": True}
        edge_id = await conn.fetchval(
            """INSERT INTO network_edges(instance_id,source_node_id,target_node_id,edge_type)
               VALUES($1,$2,$3,$4) RETURNING id""",
            instance_id, source_node_id, target_node_id, edge_type)
        await _record_topology_change(conn, owner_id, instance_id, "project_edge_add",
                                      f"edge:{edge_id} {source_node_id} → {target_node_id}")
    return {"ok": True, "id": edge_id}


async def detach_node(pool, owner_id: int, node_id: int) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        project_id = await conn.fetchval(
            """SELECT p.id FROM network_instances p JOIN network_nodes n ON n.instance_id=p.id
               WHERE n.id=$1 AND p.owner_id=$2""", node_id, owner_id)
        if project_id is None:
            return {"ok": False, "status": 404, "error": "Узел не найден"}
        await conn.execute("SET LOCAL lock_timeout = '3s'")
        # Тот же порядок блокировок, что в очистке из отчёта.
        await conn.execute("LOCK TABLE operation_queue IN SHARE ROW EXCLUSIVE MODE")
        if not await conn.fetchval(
            "SELECT id FROM network_instances WHERE id=$1 AND owner_id=$2 FOR UPDATE",
            project_id, owner_id,
        ):
            return {"ok": False, "status": 404, "error": "Сеть не найдена"}
        node = await conn.fetchrow(
            "SELECT node_type, ref_id, status FROM network_nodes WHERE id=$1 AND instance_id=$2 FOR UPDATE", node_id, project_id,
        )
        if node is None:
            return {"ok": False, "status": 404, "error": "Узел не найден"}
        if node["status"] == _CREATION_INTENT and node["ref_id"] is None:
            return {"ok": False, "status": 409, "error": "Сначала сверьте результат создания этого ресурса"}
        if await conn.fetchval(
            """SELECT 1 FROM operation_queue WHERE owner_id=$1 AND status='running'
               AND (op_type IN ('mass_publish','quick_post','bulk_post_chans') AND params->>'project_id'=$2
                    OR op_type='deploy_network' AND params->>'instance_id'=$2) LIMIT 1""",
            owner_id, str(project_id),
        ):
            return {"ok": False, "status": 409, "error": "Дождитесь завершения операции проекта"}
        if await conn.fetchval(
            """SELECT 1 FROM network_edges WHERE instance_id IS DISTINCT FROM $2
               AND (source_node_id=$1 OR target_node_id=$1) LIMIT 1""", node_id, project_id,
        ):
            return {"ok": False, "status": 409, "error": "У узла есть связь из другой сети"}
        removed_edges = await conn.fetch(
            """DELETE FROM network_edges WHERE instance_id=$1 AND (source_node_id=$2 OR target_node_id=$2)
               RETURNING id, source_node_id, target_node_id""",
            project_id, node_id)
        for edge in sorted(removed_edges, key=lambda row: row["id"]):
            await _record_topology_change(conn, owner_id, project_id, "project_edge_remove",
                                          f"edge:{edge['id']} {edge['source_node_id']} → {edge['target_node_id']}")
        await conn.execute("DELETE FROM network_nodes WHERE id=$1 AND instance_id=$2", node_id, project_id)
        resource = f" {node['node_type']}:{node['ref_id']}" if node["ref_id"] is not None else ""
        await _record_topology_change(conn, owner_id, project_id, "project_node_detach", f"node:{node_id}{resource}")
    return {"ok": True}


async def delete_project_edge(pool, owner_id: int, edge_id: int) -> bool:
    async with pool.acquire() as conn, conn.transaction():
        project_id = await conn.fetchval(
            """SELECT p.id FROM network_instances p JOIN network_edges e ON e.instance_id=p.id
                WHERE e.id=$1 AND p.owner_id=$2 FOR UPDATE OF p""", edge_id, owner_id)
        if project_id is None:
            return False
        edge = await conn.fetchrow(
            """DELETE FROM network_edges WHERE id=$1 AND instance_id=$2
               RETURNING source_node_id, target_node_id""", edge_id, project_id)
        if edge is None:
            return False
        await _record_topology_change(conn, owner_id, project_id, "project_edge_remove",
                                      f"edge:{edge_id} {edge['source_node_id']} → {edge['target_node_id']}")
    return True


async def add_node(pool: asyncpg.Pool, instance_id: int, node_type: str,
                   label: str, ref_id: Optional[int] = None,
                   config: dict = None) -> dict:
    """Add a node to a network instance."""
    try:
        row = await pool.fetchrow(
            '''INSERT INTO network_nodes (instance_id, node_type, label, ref_id, config)
               VALUES ($1, $2, $3, $4, $5::jsonb)
               RETURNING id''',
            instance_id, node_type, label, ref_id, json.dumps(config or {}))
        return {'ok': True, 'id': row['id']}
    except Exception as e:
        log.warning("add_node error: %s", e)
        return {'ok': False, 'error': str(e)}


async def add_edge(pool: asyncpg.Pool, instance_id: int, source_node_id: int,
                   target_node_id: int, edge_type: str = "admin",
                   config: dict = None) -> dict:
    """Add an edge between nodes."""
    try:
        row = await pool.fetchrow(
            '''INSERT INTO network_edges (instance_id, source_node_id, target_node_id, edge_type, config)
               VALUES ($1, $2, $3, $4, $5::jsonb)
               RETURNING id''',
            instance_id, source_node_id, target_node_id, edge_type,
            json.dumps(config or {}))
        return {'ok': True, 'id': row['id']}
    except Exception as e:
        log.warning("add_edge error: %s", e)
        return {'ok': False, 'error': str(e)}


async def update_node_status(pool: asyncpg.Pool, node_id: int, status: str,
                             ref_id: Optional[int] = None) -> dict:
    """Update node status after creation."""
    try:
        if ref_id:
            await pool.execute(
                'UPDATE network_nodes SET status = $1, ref_id = $2 WHERE id = $3',
                status, ref_id, node_id)
        else:
            await pool.execute(
                'UPDATE network_nodes SET status = $1 WHERE id = $2',
                status, node_id)
        return {'ok': True}
    except Exception as e:
        log.warning("update_node_status error: %s", e)
        return {'ok': False, 'error': str(e)}


async def get_network_stats(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Get network statistics."""
    try:
        templates = await pool.fetchval(
            'SELECT COUNT(*) FROM network_templates WHERE owner_id = $1', owner_id)
        instances = await pool.fetchval(
            'SELECT COUNT(*) FROM network_instances WHERE owner_id = $1', owner_id)
        nodes = await pool.fetchval(
            '''SELECT COUNT(*) FROM network_nodes ni
               JOIN network_instances ni2 ON ni2.id = ni.instance_id
               WHERE ni2.owner_id = $1''', owner_id)
        edges = await pool.fetchval(
            '''SELECT COUNT(*) FROM network_edges ne
               JOIN network_instances ni ON ni.id = ne.instance_id
               WHERE ni.owner_id = $1''', owner_id)
        return {
            'templates': templates or 0,
            'instances': instances or 0,
            'total_nodes': nodes or 0,
            'total_edges': edges or 0,
        }
    except Exception as e:
        log.warning("get_network_stats error: %s", e)
        return {'templates': 0, 'instances': 0, 'total_nodes': 0, 'total_edges': 0}


# ── Развёртывание связки: чистое планирование (без БД/Telegram) ──────────────

# ── Шаблоны топологии ────────────────────────────────────────────────────────
# Экран создания сети давал выбрать шаблон (хаб-спицы, цепочка, меш, дерево) и
# даже отдельное действие «Создать сеть по шаблону» с подтверждением, а параметр
# `template` обработчик не читал вовсе: получалась ПУСТАЯ сеть с подписью
# «✅ Сеть по шаблону создана». Здесь шаблон описан данными, применяется одним
# проходом и проверяется тестом.
#
# Узлы — каналы: их умеет создавать фабрика (`_NODE_FACTORY["channel"]`), значит
# план развёртывания по такой сети выполним, а не декоративен. Рёбра —
# `crosspost`: это то, ради чего связку каналов и строят.
TOPOLOGY_TEMPLATES: dict[str, dict] = {
    "hub_spoke": {
        "label": "Хаб-спицы",
        "labels": ["Хаб", "Спица 1", "Спица 2", "Спица 3", "Спица 4"],
        # Из хаба материал расходится по спицам.
        "edges": [(0, 1), (0, 2), (0, 3), (0, 4)],
    },
    "chain": {
        "label": "Цепочка",
        "labels": ["Звено 1", "Звено 2", "Звено 3", "Звено 4"],
        "edges": [(0, 1), (1, 2), (2, 3)],
    },
    "mesh": {
        "label": "Меш",
        "labels": ["Узел 1", "Узел 2", "Узел 3", "Узел 4"],
        # Каждый с каждым, по одному ребру на пару.
        "edges": [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)],
    },
    "tree": {
        "label": "Дерево",
        "labels": ["Корень", "Ветка 1", "Ветка 2",
                   "Лист 1", "Лист 2", "Лист 3", "Лист 4"],
        "edges": [(0, 1), (0, 2), (1, 3), (1, 4), (2, 5), (2, 6)],
    },
}

_TEMPLATE_NODE_TYPE = "channel"
_TEMPLATE_EDGE_TYPE = "crosspost"


def topology_template(name: str) -> dict | None:
    """Описание шаблона: {label, nodes:[{type,label}], edges:[(i,j,type)]}.

    Чистая функция — ею же проверяется, что в шаблоне нет ребра в несуществующий
    узел и нет узла, который фабрика не умеет создавать.
    """
    tpl = TOPOLOGY_TEMPLATES.get((name or "").strip().lower())
    if not tpl:
        return None
    return {
        "key": (name or "").strip().lower(),
        "label": tpl["label"],
        "nodes": [{"type": _TEMPLATE_NODE_TYPE, "label": lbl} for lbl in tpl["labels"]],
        "edges": [(i, j, _TEMPLATE_EDGE_TYPE) for i, j in tpl["edges"]],
    }


async def apply_template(conn: asyncpg.Connection, instance_id: int, template: dict) -> dict:
    """Insert one reviewed topology inside the caller's create transaction."""
    labels = [node["label"] for node in template["nodes"]]
    nodes = await conn.fetch(
        """INSERT INTO network_nodes (instance_id, node_type, label)
           SELECT $1, node.kind, node.label FROM unnest($2::text[], $3::text[]) AS node(kind, label)
           RETURNING id, label""",
        instance_id, [node["type"] for node in template["nodes"]], labels,
    )
    by_label = {row["label"]: row["id"] for row in nodes}
    if len(by_label) != len(labels) or set(by_label) != set(labels):
        raise RuntimeError("Incomplete network template nodes")
    ids = [by_label[label] for label in labels]
    edges = template["edges"]
    written = await conn.fetchval(
        """WITH inserted AS (
               INSERT INTO network_edges (instance_id, source_node_id, target_node_id, edge_type)
               SELECT $1, edge.src, edge.dst, edge.kind
               FROM unnest($2::int[], $3::int[], $4::text[]) AS edge(src, dst, kind)
               RETURNING id
           ) SELECT count(*) FROM inserted""",
        instance_id, [ids[i] for i, _, _ in edges], [ids[j] for _, j, _ in edges],
        [kind for _, _, kind in edges],
    )
    if written != len(edges):
        raise RuntimeError("Incomplete network template edges")
    return {"template": template["key"], "template_label": template["label"],
            "nodes": len(nodes), "edges": written}


_NODE_FACTORY = {
    "channel": {"label": "канал", "factory": "channel"},
    "group": {"label": "группу", "factory": "group"},
    "chat": {"label": "чат", "factory": "group"},
    "bot": {"label": "бота", "factory": "bot"},
    "node": {"label": "ноду-сообщество", "factory": "community"},
    "community": {"label": "ноду-сообщество", "factory": "community"},
}

_EDGE_ACTION = {
    "admin": "Назначить {src} администратором {dst}",
    "attach": "Прикрепить {dst} к {src}",
    "link": "Связать {src} ↔ {dst}",
    "crosspost": "Настроить кросспостинг {src} → {dst}",
}


def plan_deployment(nodes: list[dict], edges: list[dict]) -> dict:
    """Separate worker-supported steps, local-only links and launch blockers."""
    by_id = {n["id"]: n for n in nodes}
    steps: list[dict] = []
    blockers: list[dict] = []
    factories: dict[str, int] = {}
    blocked_ids = set()
    ntypes = {n["id"]: (n.get("type") or "").lower() for n in nodes}
    for n in nodes:
        if n.get("object_id"):
            continue
        node_id, kind = n["id"], ntypes[n["id"]]
        meta = _NODE_FACTORY.get(kind)
        label = n.get("label") or (meta["label"] if meta else "узел")
        if n.get("status") == _CREATION_INTENT:
            blocked_ids.add(node_id)
            blockers.append({"code": _CREATION_INTENT, "node_id": node_id,
                             "text": f"{label}: Telegram мог создать ресурс. Сверьте его, прежде чем продолжить."})
            continue
        if kind == "bot":
            text = f"{label}: привяжите существующего бота. Развёртывание сетки само ботов не создаёт."
        elif not meta:
            text = f"{label}: для этого типа нет шага создания. Привяжите свой ресурс."
        else:
            factory = meta["factory"]
            factories[factory] = factories.get(factory, 0) + 1
            steps.append({"kind": "create", "node_id": node_id, "factory": factory,
                          "text": f"Создать {label} (фабрика: {meta['label']})"})
            continue
        blocked_ids.add(node_id)
        blockers.append({"code": "missing_bot_binding" if kind == "bot" else "unsupported_node",
                         "node_id": node_id, "text": text})
    create = len(steps)
    local_links = 0
    channels = {"channel", "group", "chat"}
    discussions = channels - {"channel"}
    for e in edges:
        source, target = e.get("from_id"), e.get("to_id")
        action = (e.get("type") or "").lower()
        src = e.get("from_label") or by_id.get(source, {}).get("label") or "#"
        dst = e.get("to_label") or by_id.get(target, {}).get("label") or "#"
        st, dt = ntypes.get(source), ntypes.get(target)
        issue = None
        if st is None or dt is None or source == target:
            issue = "Проверьте конечные узлы связи"
        elif action in ("ownership", "partnership"):
            local_links += 1
            continue
        elif source in blocked_ids or target in blocked_ids:
            issue = "Сначала привяжите недостающие ресурсы"
        elif action == "admin" and not (st in ("bot", "account") and dt in channels):
            issue = "Для связи администратора нужны бот или аккаунт и канал или чат"
        elif action in ("attach", "link") and not (
            (st == "channel" and dt in discussions) or (dt == "channel" and st in discussions)
        ):
            issue = "Обсуждение связывает канал и группу"
        elif action == "crosspost" and not (st in channels and dt in channels):
            issue = "Кросспостинг требует каналы или чаты"
        elif action not in _EDGE_ACTION:
            issue = "У связи нет поддерживаемого действия"
        if issue:
            blockers.append({"code": "blocked_edge", "text": f"{src} → {dst}: {issue}."})
            continue
        steps.append({"kind": "wire", "edge_type": action, "text": _EDGE_ACTION[action].format(src=src, dst=dst)})
    return {"steps": steps, "create": create, "wire": len(steps)-create, "factories": factories,
            "blockers": blockers, "local_links": local_links, "ready": bool(steps) and not blockers}


async def get_graph_data(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Get graph data for visualization across all user instances."""
    try:
        instances = await pool.fetch(
            '''SELECT ni.id, ni.name, ni.status, ni.nodes, ni.edges
               FROM network_instances ni
               WHERE ni.owner_id = $1
               ORDER BY ni.created_at DESC''',
            owner_id)
        if not instances:
            return {'ok': True, 'nodes': [], 'edges': [], 'instances': []}

        all_nodes: list[dict] = []
        all_edges: list[dict] = []
        instance_summaries: list[dict] = []

        for inst in instances:
            inst_id = inst['id']
            inst_name = inst['name']
            inst_status = inst['status']
            inst_nodes = await pool.fetch(
                'SELECT * FROM network_nodes WHERE instance_id = $1', inst_id)
            inst_edges = await pool.fetch(
                'SELECT * FROM network_edges WHERE instance_id = $1', inst_id)

            node_map: dict[int, int] = {}
            for n in inst_nodes:
                global_idx = len(all_nodes)
                node_map[n['id']] = global_idx
                all_nodes.append({
                    'id': global_idx,
                    'instance_id': inst_id,
                    'instance_name': inst_name,
                    'db_id': n['id'],
                    'label': n['label'] or f"Node {n['id']}",
                    'type': n['node_type'],
                    'status': n['status'],
                })

            for e in inst_edges:
                src = node_map.get(e['source_node_id'])
                tgt = node_map.get(e['target_node_id'])
                if src is not None and tgt is not None:
                    all_edges.append({
                        'source': src,
                        'target': tgt,
                        'type': e['edge_type'],
                    })

            instance_summaries.append({
                'id': inst_id,
                'name': inst_name,
                'status': inst_status,
                'node_count': len(inst_nodes),
                'edge_count': len(inst_edges),
            })

        return {
            'ok': True,
            'nodes': all_nodes,
            'edges': all_edges,
            'instances': instance_summaries,
        }
    except Exception as e:
        log.warning("get_graph_data error: %s", e)
        return {'ok': False, 'error': str(e), 'nodes': [], 'edges': [], 'instances': []}


async def get_graph_clusters(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Cluster nodes by connectivity using union-find."""
    try:
        graph_data = await get_graph_data(pool, owner_id)
        if not graph_data.get('ok'):
            return {'ok': False, 'error': graph_data.get('error', 'Failed to get graph data')}

        nodes = graph_data['nodes']
        edges = graph_data['edges']
        n = len(nodes)
        if n == 0:
            return {'ok': True, 'clusters': [], 'node_cluster_map': {}}

        parent = list(range(n))
        rank = [0] * n

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra == rb:
                return
            if rank[ra] < rank[rb]:
                ra, rb = rb, ra
            parent[rb] = ra
            if rank[ra] == rank[rb]:
                rank[ra] += 1

        for edge in edges:
            union(edge['source'], edge['target'])

        cluster_map: dict[int, list[int]] = {}
        node_cluster_map: dict[int, int] = {}
        for i in range(n):
            root = find(i)
            if root not in cluster_map:
                cluster_map[root] = []
            cluster_map[root].append(i)
            node_cluster_map[i] = root

        clusters = []
        for idx, (_, member_ids) in enumerate(cluster_map.items()):
            cluster_nodes = [nodes[mid] for mid in member_ids]
            type_counts: dict[str, int] = {}
            for cn in cluster_nodes:
                t = cn['type']
                type_counts[t] = type_counts.get(t, 0) + 1
            clusters.append({
                'cluster_id': idx,
                'size': len(member_ids),
                'nodes': member_ids,
                'type_distribution': type_counts,
            })

        clusters.sort(key=lambda c: c['size'], reverse=True)
        return {'ok': True, 'clusters': clusters, 'node_cluster_map': node_cluster_map}
    except Exception as e:
        log.warning("get_graph_clusters error: %s", e)
        return {'ok': False, 'error': str(e)}


async def find_shortest_path(pool: asyncpg.Pool, owner_id: int,
                             source_id: int, target_id: int) -> dict:
    """Find shortest path between two nodes via BFS."""
    try:
        graph_data = await get_graph_data(pool, owner_id)
        if not graph_data.get('ok'):
            return {'ok': False, 'error': graph_data.get('error', 'Failed to get graph data')}

        nodes = graph_data['nodes']
        edges = graph_data['edges']

        db_to_global: dict[int, int] = {}
        for node in nodes:
            if node['db_id'] == source_id and source_id not in db_to_global:
                db_to_global[source_id] = node['id']
            if node['db_id'] == target_id and target_id not in db_to_global:
                db_to_global[target_id] = node['id']

        src_global = db_to_global.get(source_id)
        tgt_global = db_to_global.get(target_id)

        if src_global is None or tgt_global is None:
            return {'ok': False, 'error': 'Source or target node not found'}

        adj: dict[int, list[int]] = {}
        for edge in edges:
            adj.setdefault(edge['source'], []).append(edge['target'])
            adj.setdefault(edge['target'], []).append(edge['source'])

        from collections import deque
        queue: deque[int] = deque([src_global])
        prev: dict[int, int | None] = {src_global: None}

        while queue:
            current = queue.popleft()
            if current == tgt_global:
                break
            for neighbor in adj.get(current, []):
                if neighbor not in prev:
                    prev[neighbor] = current
                    queue.append(neighbor)

        if tgt_global not in prev:
            return {'ok': True, 'found': False, 'path': [], 'length': -1}

        path_ids: list[int] = []
        cur: int | None = tgt_global
        while cur is not None:
            path_ids.append(cur)
            cur = prev.get(cur)
        path_ids.reverse()

        path_nodes = [nodes[pid] for pid in path_ids]
        return {
            'ok': True,
            'found': True,
            'path': path_nodes,
            'length': len(path_ids) - 1,
        }
    except Exception as e:
        log.warning("find_shortest_path error: %s", e)
        return {'ok': False, 'error': str(e)}


async def get_community_detection(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Detect communities using label propagation algorithm."""
    try:
        graph_data = await get_graph_data(pool, owner_id)
        if not graph_data.get('ok'):
            return {'ok': False, 'error': graph_data.get('error', 'Failed to get graph data')}

        nodes = graph_data['nodes']
        edges = graph_data['edges']
        n = len(nodes)
        if n == 0:
            return {'ok': True, 'communities': [], 'node_community_map': {}}

        import random
        adj: dict[int, list[int]] = {}
        for edge in edges:
            adj.setdefault(edge['source'], []).append(edge['target'])
            adj.setdefault(edge['target'], []).append(edge['source'])

        label = list(range(n))
        max_iterations = n * 10
        order = list(range(n))

        for _ in range(max_iterations):
            random.shuffle(order)
            changed = False
            for node_idx in order:
                neighbors = adj.get(node_idx, [])
                if not neighbors:
                    continue
                freq: dict[int, int] = {}
                for nb in neighbors:
                    nb_label = label[nb]
                    freq[nb_label] = freq.get(nb_label, 0) + 1
                best_label = max(freq, key=freq.get)  # type: ignore[arg-type]
                if label[node_idx] != best_label:
                    label[node_idx] = best_label
                    changed = True
            if not changed:
                break

        community_map: dict[int, list[int]] = {}
        node_community_map: dict[int, int] = {}
        for i in range(n):
            lbl = label[i]
            community_map.setdefault(lbl, []).append(i)
            node_community_map[i] = lbl

        communities = []
        for idx, (_, member_ids) in enumerate(community_map.items()):
            community_nodes = [nodes[mid] for mid in member_ids]
            type_counts: dict[str, int] = {}
            for cn in community_nodes:
                t = cn['type']
                type_counts[t] = type_counts.get(t, 0) + 1
            internal_edges = sum(
                1 for e in edges
                if e['source'] in member_ids and e['target'] in member_ids
            )
            total_possible = len(member_ids) * (len(member_ids) - 1) // 2
            density = internal_edges / total_possible if total_possible > 0 else 0.0
            communities.append({
                'community_id': idx,
                'size': len(member_ids),
                'nodes': member_ids,
                'type_distribution': type_counts,
                'internal_edges': internal_edges,
                'density': round(density, 4),
            })

        communities.sort(key=lambda c: c['size'], reverse=True)
        return {
            'ok': True,
            'communities': communities,
            'node_community_map': node_community_map,
            'num_communities': len(communities),
        }
    except Exception as e:
        log.warning("get_community_detection error: %s", e)
        return {'ok': False, 'error': str(e)}
