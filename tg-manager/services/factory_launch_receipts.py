"""Receipts for one explicitly confirmed Mini App Factory submission."""
from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import UUID


class FactoryReceiptConflict(ValueError):
    """A request ID cannot be reused for a different intent."""


@dataclass(frozen=True)
class FactoryLaunch:
    key: UUID
    digest: str


def parse_factory_launch(data):
    raw = data.get("request_id")
    if not isinstance(raw, str) or len(raw) != 36:
        raise ValueError("Некорректный номер запроса")
    try:
        key = UUID(raw)
        if key.version != 4 or str(key) != raw.lower():
            raise ValueError
        body = {k: v for k, v in data.items() if k != "request_id"}
        wire = json.dumps(body, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("Некорректный запрос Фабрики") from exc
    return FactoryLaunch(key, sha256(wire.encode()).hexdigest())


async def find_factory_receipt(db, owner, op_type, key, digest=None):
    row = await db.fetchrow(
        """SELECT op_type, payload_sha256, op_id, resource_count
           FROM factory_launch_receipts WHERE owner_id=$1 AND request_id=$2""",
        owner, key,
    )
    if row and (row["op_type"] != op_type or
                (digest is not None and row["payload_sha256"] not in (digest, ""))):
        raise FactoryReceiptConflict("Этот номер запроса уже относится к другой операции")
    return row


async def lock_factory_launch(conn, owner, key):
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"factory-launch|{owner}|{key}",
    )


async def inspect_factory_launch(pool, owner, op_type, data):
    """Read an owner-scoped receipt or atomically close a never-accepted launch."""
    lookup = "receipt_only" in data
    abandon = "abandon_request" in data
    if "request_id" not in data and not lookup and not abandon:
        return None, None, False
    if lookup or abandon:
        mode = "receipt_only" if lookup else "abandon_request"
        if data.get(mode) is not True or set(data) != {mode, "request_id"}:
            raise ValueError("Для проверки нужен только номер запроса")
    launch = parse_factory_launch(data)
    row = await find_factory_receipt(pool, owner, op_type, launch.key, None if lookup or abandon else launch.digest)
    if abandon and row is None:
        async with pool.acquire() as conn, conn.transaction():
            await lock_factory_launch(conn, owner, launch.key)
            row = await find_factory_receipt(conn, owner, op_type, launch.key)
            if row is None:
                row = await conn.fetchrow(
                    """INSERT INTO factory_launch_receipts
                       (owner_id, request_id, op_type, payload_sha256, resource_count)
                       VALUES($1, $2, $3, '', 0)
                       RETURNING op_id, resource_count, payload_sha256""",
                    owner, launch.key, op_type,
                )
    return launch, row, lookup or abandon


def factory_receipt_response(row):
    if row["payload_sha256"] == "":
        return dict(ok=True, replayed=True, abandoned=True)
    op_id = row["op_id"]
    return dict(ok=True, replayed=True, op_id=op_id, operation_id=str(op_id) if op_id else None,
                count=row["resource_count"], removed=op_id is None)
