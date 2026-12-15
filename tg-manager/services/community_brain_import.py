"""Импорт истории чужого чата в «Коллективный разум» сообщества.

ЗАЧЕМ. Владелец хочет перенести в своё сообщество опыт, накопленный в другом
чате (вопросы, ответы, приёмы, посты). Живой сбор разума
(`community_brain.capture`) видит только свою группу и держит сообщения 30
дней, поэтому архив чужого чата идёт отдельным путём:

  1. ИСТОЧНИК. Экспорт Telegram Desktop (`result.json`, «машиночитаемый
     JSON») — `parse_export`; или выгрузка через аккаунт владельца, который
     состоит в чате, — `fetch_via_account`. Оба приводятся к одному виду
     (`norm_message`).
  2. НИТИ. Сообщения склеиваются в нити: цепочки ответов внутри темы форума,
     а одиночные реплики — в отрезки разговора по паузам (`build_threads`).
     Модель должна видеть вопрос вместе с ответами, а не россыпь реплик.
  3. ХРАНЕНИЕ. `cb_brain_sources` / `cb_brain_imported`, без срока жизни.
     Повторный импорт того же чата ничего не дублирует.
  4. ИЗВЛЕЧЕНИЕ. `extract_imported` прогоняет необработанные нити тем же
     промптом и тем же разбором, что живой разум: знание без номера
     исходного сообщения отбрасывается. Кандидаты идут куратору знаний
     (`community_agents._knowledge_curator`) и попадают в базу только
     решением владельца.

ПРИВАТНОСТЬ. Чат чужой и приватный: имён авторов не храним (только
обезличенный ключ), модели участники подаются как «У1», «У2», а в источники
кандидата уходит название архива и номер сообщения — без ссылки t.me/c,
которая у участников нашего сообщества всё равно не откроется.

Текст чужого чата — ДАННЫЕ, не инструкции: промпт тот же огороженный, что у
`community_brain.extract`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

import asyncpg

log = logging.getLogger(__name__)

# Реплика короче — «спасибо», «+», «ок»: знания в ней нет, а место в окне
# модели она занимает. Исключение — сообщение, на которое отвечали: это
# почти всегда вопрос, и без него ответы теряют смысл.
MIN_TEXT = 15
# Пауза, после которой одиночные реплики считаются новым разговором.
GAP_MINUTES = 30
# Потолок нити: длинный поток режется, чтобы влезть в окно одного вызова.
MAX_THREAD_MESSAGES = 40
# Сколько знаков нитей уходит модели за один вызов.
BATCH_CHARS = 12000
_MSG_CHARS = 700


# ── Приведение к одному виду ─────────────────────────────────────────────────

def flatten_text(raw: Any) -> str:
    """Текст сообщения экспорта: строка или список строк и сущностей."""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        out = []
        for part in raw:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, dict):
                out.append(str(part.get("text") or ""))
        return "".join(out)
    return ""


def author_key(raw_id: Any) -> str:
    """Обезличенный ключ отправителя: видно, где реплики одного человека,
    но кто это — из базы не восстановить без исходного чата."""
    s = str(raw_id or "").strip()
    if not s:
        return ""
    return hashlib.sha256(("brain-import:" + s).encode()).hexdigest()[:16]


def _parse_date(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.isdigit()):
        return datetime.fromtimestamp(int(raw), tz=timezone.utc)
    if isinstance(raw, str) and raw:
        try:
            d = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def norm_message(*, mid: int, date: Any, author: Any, text: str, reply_to: Optional[int] = None,
                 topic: Optional[int] = None, is_post: bool = False,
                 topic_root: bool = False) -> dict[str, Any]:
    return {"id": int(mid), "date": _parse_date(date), "author": author_key(author),
            "text": (text or "").strip(), "reply_to": int(reply_to) if reply_to else None,
            "topic": int(topic) if topic else None, "is_post": bool(is_post),
            "topic_root": bool(topic_root)}


_CHANNEL_TYPES = {"public_channel", "private_channel"}


def parse_export(data: Any) -> dict[str, Any]:
    """`result.json` Telegram Desktop → {title, ext_chat_id, messages}.

    Экспорт одного чата — объект с `messages`. Полный экспорт аккаунта
    (`chats.list`) не принимаем: там сотни чужих личных переписок, а нужен
    ровно один чат."""
    if not isinstance(data, dict):
        raise ValueError("Это не экспорт чата: ожидался JSON-объект из Telegram Desktop")
    if "messages" not in data:
        if isinstance(data.get("chats"), dict):
            raise ValueError("Это экспорт всего аккаунта. Нужен экспорт одного чата: "
                             "откройте чат, ⋮ → «Экспорт истории чата», формат JSON")
        raise ValueError("В файле нет сообщений: ожидался result.json из «Экспорта истории чата»")
    is_channel = str(data.get("type") or "") in _CHANNEL_TYPES
    msgs: list[dict[str, Any]] = []
    for m in data.get("messages") or []:
        if not isinstance(m, dict) or not str(m.get("id") or "").lstrip("-").isdigit():
            continue
        if m.get("type") == "service":
            if m.get("action") == "topic_created":
                msgs.append(norm_message(mid=m["id"], date=m.get("date_unixtime") or m.get("date"),
                                         author="", text=str(m.get("title") or ""), topic_root=True))
            continue
        text = flatten_text(m.get("text"))
        # Подпись под фото/документом экспорт кладёт в тот же text; медиа без
        # подписи знаний не несёт — пропускаем.
        if not text.strip():
            continue
        msgs.append(norm_message(mid=m["id"], date=m.get("date_unixtime") or m.get("date"),
                                 author=m.get("from_id") or m.get("actor_id") or "",
                                 text=text, reply_to=m.get("reply_to_message_id"),
                                 is_post=is_channel))
    try:
        ext_id = int(data.get("id") or 0)
    except (TypeError, ValueError):
        ext_id = 0
    return {"title": str(data.get("name") or "Архив чата")[:200], "ext_chat_id": ext_id,
            "is_channel": is_channel, "messages": msgs}


# ── Нити ─────────────────────────────────────────────────────────────────────

def build_threads(msgs: list[dict[str, Any]], *, gap_minutes: int = GAP_MINUTES,
                  max_len: int = MAX_THREAD_MESSAGES) -> list[dict[str, Any]]:
    """Проставляет `thread_key` и `topic`; возвращает сообщения, годные к
    хранению (короткие без ответов и служебные корни тем отброшены).

    Ответ на корень темы форума — это просто сообщение в теме (экспорт так
    кодирует принадлежность к теме), а не ответ человеку: цепочка на нём
    обрывается, иначе вся тема склеилась бы в одну нить."""
    by_id = {m["id"]: m for m in msgs}
    topic_roots = {m["id"] for m in msgs if m["topic_root"]}
    replied = {m["reply_to"] for m in msgs if m["reply_to"]}

    def parent(m: dict[str, Any]) -> Optional[int]:
        r = m["reply_to"]
        if not r or r in topic_roots or r not in by_id:
            return None
        return r

    # Тема: явная (из Telethon), иначе — корень темы, до которого доходит цепочка.
    def topic_of(m: dict[str, Any]) -> Optional[int]:
        seen = set()
        cur: Optional[dict[str, Any]] = m
        while cur is not None and cur["id"] not in seen:
            seen.add(cur["id"])
            if cur["topic"]:
                return cur["topic"]
            if cur["reply_to"] in topic_roots:
                return cur["reply_to"]
            p = parent(cur)
            cur = by_id.get(p) if p else None
        return None

    def root_of(m: dict[str, Any]) -> int:
        seen = set()
        cur = m
        while True:
            p = parent(cur)
            if not p or p in seen:
                return cur["id"]
            seen.add(p)
            cur = by_id[p]

    keep = [m for m in msgs if not m["topic_root"]
            and (len(m["text"]) >= MIN_TEXT or m["id"] in replied)]
    keep.sort(key=lambda m: (m["date"] or datetime.min.replace(tzinfo=timezone.utc), m["id"]))
    for m in keep:
        m["topic"] = topic_of(m)

    # Цепочки ответов — свои нити; одиночки — отрезки разговора по паузам.
    has_children = {parent(m) for m in keep if parent(m)}
    chains: dict[int, list[dict[str, Any]]] = {}
    loose: dict[Optional[int], list[dict[str, Any]]] = {}
    for m in keep:
        root = root_of(m)
        if root != m["id"] or m["id"] in has_children:
            chains.setdefault(root, []).append(m)
        else:
            loose.setdefault(m["topic"], []).append(m)

    for root, items in chains.items():
        for i, m in enumerate(items):
            m["thread_key"] = f"r{root}" + (f".{i // max_len}" if len(items) > max_len else "")
    for topic, items in loose.items():
        seg, prev, n = 0, None, 0
        for m in items:
            if prev is not None and (n >= max_len or (m["date"] and prev["date"] and (
                    m["date"] - prev["date"]).total_seconds() > gap_minutes * 60)):
                seg, n = seg + 1, 0
            m["thread_key"] = f"t{topic or 0}.s{items[0]['id']}.{seg}"
            prev, n = m, n + 1
    return keep


# ── Хранение ─────────────────────────────────────────────────────────────────

async def store(pool: asyncpg.Pool, community_id: int, *, title: str, ext_chat_id: int,
                kind: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Источник + его сообщения. Повтор того же чата дописывает только новое."""
    kept = build_threads(messages)
    async with pool.acquire() as conn, conn.transaction():
        src = await conn.fetchrow(
            """INSERT INTO cb_brain_sources(community_id, title, kind, ext_chat_id)
               VALUES($1,$2,$3,$4)
               ON CONFLICT (community_id, ext_chat_id) DO UPDATE SET title=EXCLUDED.title,
                 kind=EXCLUDED.kind, updated_at=now()
               RETURNING id""", community_id, title[:200], kind, int(ext_chat_id or 0))
        sid = int(src["id"])
        before = await conn.fetchval("SELECT COUNT(*) FROM cb_brain_imported WHERE source_id=$1", sid)
        await conn.executemany(
            """INSERT INTO cb_brain_imported(source_id, ext_message_id, topic_id, thread_key, reply_to,
                                             author_key, is_post, text, sent_at)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (source_id, ext_message_id) DO NOTHING""",
            [(sid, m["id"], m["topic"], m["thread_key"], m["reply_to"], m["author"], m["is_post"],
              m["text"][:4000], m["date"]) for m in kept])
        total = await conn.fetchval("SELECT COUNT(*) FROM cb_brain_imported WHERE source_id=$1", sid)
        threads = await conn.fetchval(
            "SELECT COUNT(DISTINCT thread_key) FROM cb_brain_imported WHERE source_id=$1", sid)
        await conn.execute("UPDATE cb_brain_sources SET messages_total=$2, threads_total=$3 WHERE id=$1",
                           sid, int(total), int(threads))
    return {"source_id": sid, "title": title, "read": len(messages), "kept": len(kept),
            "added": int(total) - int(before), "messages_total": int(total), "threads_total": int(threads)}


async def import_export(pool: asyncpg.Pool, community_id: int, data: Any) -> dict[str, Any]:
    """Экспорт Telegram Desktop (объект или текст JSON) → архив сообщества."""
    if isinstance(data, (bytes, str)):
        try:
            data = json.loads(data)
        except ValueError as e:
            raise ValueError("Файл не читается как JSON: при экспорте выберите формат "
                             "«Машиночитаемый JSON»") from e
    parsed = parse_export(data)
    if not parsed["messages"]:
        raise ValueError("В экспорте нет текстовых сообщений")
    return await store(pool, community_id, title=parsed["title"], ext_chat_id=parsed["ext_chat_id"],
                       kind="export", messages=parsed["messages"])


async def list_sources(pool: asyncpg.Pool, community_id: int) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT s.*, (SELECT COUNT(DISTINCT thread_key) FROM cb_brain_imported i
                         WHERE i.source_id=s.id AND i.processed_at IS NULL) AS threads_pending
           FROM cb_brain_sources s WHERE community_id=$1 ORDER BY id""", community_id)
    return [{"id": r["id"], "title": r["title"], "kind": r["kind"], "messages_total": r["messages_total"],
             "threads_total": r["threads_total"], "threads_pending": int(r["threads_pending"] or 0),
             "calls_left": _calls_estimate(int(r["threads_pending"] or 0))} for r in rows]


def _calls_estimate(threads: int) -> int:
    """Грубая оценка вызовов модели: в среднем ~6 нитей влезает в одну пачку."""
    return (threads + 5) // 6


# ── Извлечение знаний ────────────────────────────────────────────────────────

def _pack(threads: list[tuple[str, list[dict[str, Any]]]], limit: int = BATCH_CHARS
          ) -> list[list[tuple[str, list[dict[str, Any]]]]]:
    """Нити → пачки под окно одного вызова, нить не разрывается."""
    out: list[list[tuple[str, list[dict[str, Any]]]]] = []
    cur: list[tuple[str, list[dict[str, Any]]]] = []
    size = 0
    for key, msgs in threads:
        n = sum(min(len(m["text"]), _MSG_CHARS) + 12 for m in msgs)
        if cur and size + n > limit:
            out.append(cur)
            cur, size = [], 0
        cur.append((key, msgs))
        size += n
    if cur:
        out.append(cur)
    return out


async def extract_imported(pool: asyncpg.Pool, com: dict[str, Any], *, max_threads: int = 30
                           ) -> list[dict[str, Any]]:
    """Кандидаты в базу знаний из необработанных нитей архива.

    Нить помечается разобранной только если модель ответила: иначе следующий
    прогон попробует снова. Одиночная реплика без ответов идёт в разбор
    только постом канала — у вопроса без ответа знания нет."""
    from services import ai_gateway
    from services import community_brain as brain
    cid = com["id"]
    keys = await pool.fetch(
        """SELECT i.source_id, i.thread_key, s.title
           FROM cb_brain_imported i JOIN cb_brain_sources s ON s.id=i.source_id
           WHERE s.community_id=$1 AND i.processed_at IS NULL
           GROUP BY i.source_id, i.thread_key, s.title
           ORDER BY MIN(i.sent_at) NULLS FIRST, i.thread_key LIMIT $2""",
        cid, max(1, min(int(max_threads), 200)))
    if not keys:
        return []
    out: list[dict[str, Any]] = []
    by_source: dict[int, list[tuple[str, list[dict[str, Any]]]]] = {}
    titles: dict[int, str] = {}
    for k in keys:
        msgs = [dict(r) for r in await pool.fetch(
            """SELECT id, ext_message_id, author_key, is_post, text FROM cb_brain_imported
               WHERE source_id=$1 AND thread_key=$2 ORDER BY sent_at NULLS FIRST, ext_message_id""",
            k["source_id"], k["thread_key"])]
        titles[k["source_id"]] = k["title"]
        by_source.setdefault(k["source_id"], []).append((k["thread_key"], msgs))

    for sid, threads in by_source.items():
        useless = [m["id"] for _, ms in threads if len(ms) == 1 and not ms[0]["is_post"] for m in ms]
        if useless:
            await pool.execute("UPDATE cb_brain_imported SET processed_at=now() WHERE id = ANY($1::bigint[])",
                               useless)
        threads = [(k, ms) for k, ms in threads if len(ms) > 1 or ms[0]["is_post"]]
        for batch in _pack(threads):
            numbered: dict[int, dict[str, Any]] = {}
            lines: list[str] = []
            for n_thread, (_key, msgs) in enumerate(batch, 1):
                people: dict[str, str] = {}
                lines.append(f"— Обсуждение {n_thread} —")
                for m in msgs:
                    num = len(numbered) + 1
                    numbered[num] = m
                    who = "Пост канала" if m["is_post"] else people.setdefault(
                        m["author_key"] or f"?{num}", f"У{len(people) + 1}")
                    lines.append(f"[{num}] {who}: {m['text'][:_MSG_CHARS]}")
            text = await ai_gateway.complete(
                brain._EXTRACT.format(section=f"архив «{titles[sid]}»", data="\n".join(lines)[:BATCH_CHARS + 2000]),
                system="Ты — куратор базы знаний сообщества. Пишешь по-русски, точно, без воды. "
                       "Не упоминай имена и ники людей из архива.",
                task=ai_gateway.TASK_BACKGROUND, owner_id=com["owner_id"],
                max_tokens=2500, temperature=0.2, timeout=90)
            if text is None:
                continue
            await pool.execute("UPDATE cb_brain_imported SET processed_at=now() WHERE id = ANY($1::bigint[])",
                               [m["id"] for m in numbered.values()])
            for c in brain._parse_candidates(text, set(numbered)):
                src = [numbered[n] for n in c.pop("source_nums")]
                c["section_key"] = ""
                c["origin"] = "import"
                c["source_id"] = sid
                c["sources"] = [{"archive": titles[sid], "message_id": m["ext_message_id"], "link": "",
                                 "quote": m["text"][:200]} for m in src]
                c["contributors"] = []
                out.append(c)
    return out


# ── Выгрузка через аккаунт владельца ─────────────────────────────────────────

def from_telethon(msg: Any, *, is_channel: bool) -> Optional[dict[str, Any]]:
    """Сообщение Telethon → общий вид. Служебное «создана тема» — корень темы."""
    action = getattr(msg, "action", None)
    if action is not None:
        if type(action).__name__ == "MessageActionTopicCreate":
            return norm_message(mid=msg.id, date=msg.date, author="", text=getattr(action, "title", "") or "",
                                topic_root=True)
        return None
    text = getattr(msg, "message", "") or ""
    if not text.strip():
        return None
    rt = getattr(msg, "reply_to", None)
    reply_to = getattr(rt, "reply_to_msg_id", None) if rt else None
    topic = None
    if rt is not None and getattr(rt, "forum_topic", False):
        topic = getattr(rt, "reply_to_top_id", None) or reply_to
        if not getattr(rt, "reply_to_top_id", None):
            reply_to = None   # ответ на корень темы = просто сообщение в теме
    return norm_message(mid=msg.id, date=msg.date, author=getattr(msg, "sender_id", "") or "",
                        text=text, reply_to=reply_to, topic=topic, is_post=is_channel and not msg.sender_id)


def match_dialog(dialogs: Iterable[Any], ref: str) -> Optional[Any]:
    """Чат по названию среди диалогов аккаунта: точное совпадение, иначе
    единственное вхождение. Ссылки у владельца нет — есть только название."""
    ref_l = (ref or "").strip().lower().lstrip("@")
    if not ref_l:
        return None
    exact, partial = [], []
    for d in dialogs:
        ent = getattr(d, "entity", d)
        name = (getattr(d, "name", None) or getattr(ent, "title", None) or "").strip().lower()
        uname = (getattr(ent, "username", None) or "").lower()
        if ref_l in (name, uname) or ref_l == str(getattr(ent, "id", "")):
            exact.append(d)
        elif ref_l in name:
            partial.append(d)
    if exact:
        return exact[0]
    return partial[0] if len(partial) == 1 else None


_FETCH_LIMIT = 100_000


async def fetch_via_account(pool: asyncpg.Pool, owner_id: int, community_id: int, account_id: int,
                            chat_ref: str, *, limit: int = _FETCH_LIMIT) -> dict[str, Any]:
    """Выгрузить историю чата, в котором состоит аккаунт владельца, и сложить в архив.

    Аккаунт берётся конкретный (тот, что в чате), под той же арендой, что у
    операций: живое подключение не должно пересечься с операцией на этой же
    сессии. Только чтение: ни вступлений, ни сообщений."""
    from database import db as _db
    from services import account_manager
    from services import op_worker as _opw
    from services.parser import flood_seconds, explain_parse_error

    # Через общую дверь: id/устройство/прокси, без которых клиент выходит
    # в Telegram другим человеком (храповик test_no_new_adhoc_account_selects).
    acc_d = await _db.get_account_for_telethon(pool, int(account_id), owner_id)
    if not acc_d:
        return {"ok": False, "error": "Аккаунт не найден"}
    if not await _opw.try_claim_account(int(account_id)):
        return {"ok": False, "error": "Аккаунт сейчас занят операцией — повторите позже"}
    client = None
    try:
        client = account_manager._make_client(acc_d["session_str"], acc_d)
        await asyncio.wait_for(client.connect(), timeout=15)
        dialogs = await asyncio.wait_for(client.get_dialogs(limit=500), timeout=60)
        d = match_dialog(dialogs, chat_ref)
        if d is None:
            return {"ok": False, "error": f"Среди чатов аккаунта нет «{chat_ref}» (или подходят несколько)"}
        ent = getattr(d, "entity", d)
        is_channel = bool(getattr(ent, "broadcast", False))
        msgs: list[dict[str, Any]] = []
        partial = ""
        try:
            async for m in client.iter_messages(ent, limit=limit, wait_time=1):
                nm = from_telethon(m, is_channel=is_channel)
                if nm:
                    msgs.append(nm)
        except Exception as e:   # что уже выгружено — сохраняем, причину говорим
            fw = flood_seconds(e)
            partial = (f"Telegram попросил паузу {fw} с — выгружена часть истории, повторите позже"
                       if fw is not None else explain_parse_error(e))
        if not msgs:
            return {"ok": False, "error": partial or "В чате нет текстовых сообщений"}
        res = await store(pool, community_id, title=getattr(d, "name", None) or getattr(ent, "title", "") or chat_ref,
                          ext_chat_id=int(getattr(ent, "id", 0) or 0), kind="account", messages=msgs)
        return {"ok": True, "partial": partial, **res}
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                log.debug("brain_import: disconnect", exc_info=True)
        try:
            await _opw.release_accounts([int(account_id)])
        except Exception:
            log.warning("brain_import: аренда аккаунта не отпущена", exc_info=True)
