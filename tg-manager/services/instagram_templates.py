"""Сохранённые ответы Instagram с двумя явными подстановками без исполнения кода."""
from __future__ import annotations

from string import Formatter

from services.instagram import InstagramError
from services.token_vault import decrypt_token, encrypt_token

_FIELDS = frozenset({"name", "username"})


def parse_template(text):
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > 1000:
        raise InstagramError("Текст шаблона должен содержать от 1 до 1000 знаков")
    text = text.strip()
    try:
        parts = list(Formatter().parse(text))
    except ValueError:
        raise InstagramError("Проверьте фигурные скобки в шаблоне") from None
    if any(field is not None and (field not in _FIELDS or spec or conversion)
           for _, field, spec, conversion in parts):
        raise InstagramError("В шаблоне доступны только {name} и {username}")
    return text, parts


def render_template(text, thread):
    _, parts = parse_template(text)
    username = str(thread.get("peer_username") or "").strip()
    name = str(thread.get("peer_name") or username or "друг").strip()
    values = {"name": name, "username": username}
    # Литеральная сборка: никакого getattr, eval, вложенных форматных полей.
    result = "".join(literal + (values[field] if field else "")
                     for literal, field, _, _ in parts).strip()
    if not result or len(result) > 1000:
        raise InstagramError("После подстановки сообщение должно содержать от 1 до 1000 знаков")
    return result


def _safe(row):
    text = decrypt_token(row["text_enc"])
    if not text or text.startswith("ENC:"):
        raise InstagramError("Не удалось открыть шаблон. Проверьте ключ шифрования", 409)
    _, parts = parse_template(text)
    return {"id": row["id"], "name": row["name"], "text": text,
            "variables": sorted({field for _, field, _, _ in parts if field}),
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


async def list_templates(pool, owner_id):
    rows = await pool.fetch(
        "SELECT * FROM instagram_templates WHERE owner_id=$1 ORDER BY lower(name),id", owner_id)
    return [_safe(row) for row in rows]


async def get_template(pool, owner_id, template_id):
    if type(template_id) is not int or not 0 < template_id < 2**63:
        raise InstagramError("Неверный номер шаблона")
    row = await pool.fetchrow(
        "SELECT * FROM instagram_templates WHERE owner_id=$1 AND id=$2", owner_id, template_id)
    if not row:
        raise InstagramError("Шаблон не найден", 404)
    return _safe(row)


async def save_template(pool, owner_id, name, text, template_id=None):
    text, _ = parse_template(text)
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        raise InstagramError("Название шаблона должно содержать от 1 до 100 знаков")
    name = name.strip()
    if template_id is not None and (type(template_id) is not int or not 0 < template_id < 2**63):
        raise InstagramError("Неверный номер шаблона")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))",
                           f"instagram-templates:{owner_id}")
        duplicate = await conn.fetchval(
            "SELECT id FROM instagram_templates WHERE owner_id=$1 AND lower(name)=lower($2) "
            "AND ($3::bigint IS NULL OR id<>$3)", owner_id, name, template_id)
        if duplicate:
            raise InstagramError("Шаблон с таким названием уже существует", 409)
        if template_id is None:
            count = await conn.fetchval("SELECT count(*) FROM instagram_templates WHERE owner_id=$1", owner_id)
            if count >= 100:
                raise InstagramError("Сохранено 100 шаблонов: удалите ненужный перед добавлением", 409)
            row = await conn.fetchrow(
                "INSERT INTO instagram_templates(owner_id,name,text_enc) VALUES($1,$2,$3) RETURNING *",
                owner_id, name, encrypt_token(text))
        else:
            row = await conn.fetchrow(
                "UPDATE instagram_templates SET name=$3,text_enc=$4,updated_at=now() "
                "WHERE owner_id=$1 AND id=$2 RETURNING *", owner_id, template_id, name, encrypt_token(text))
            if not row:
                raise InstagramError("Шаблон не найден", 404)
    return _safe(row)


async def delete_template(pool, owner_id, template_id):
    await get_template(pool, owner_id, template_id)
    result = await pool.fetchval(
        "DELETE FROM instagram_templates WHERE owner_id=$1 AND id=$2 RETURNING id", owner_id, template_id)
    if not result:
        raise InstagramError("Шаблон не найден", 404)


async def preview_template(pool, owner_id, template_id, thread_id):
    from services.instagram import get_thread

    template = await get_template(pool, owner_id, template_id)
    thread = await get_thread(pool, owner_id, thread_id)
    return {"template_id": template["id"], "text": render_template(template["text"], thread)}
