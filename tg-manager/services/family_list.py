"""Общий список покупок, который сам находит продавцов (изобретение №8).

Боль. Регулярные бытовые покупки живут в переписке семьи: «купи молоко»
теряется между сообщениями, купленное никто не вычёркивает, одно и то же берут
дважды, а продавца под каждый пункт ищут заново.

Что делает. В группе появляется один живой список: пункт добавляет любой
сообщением «+ молоко», вычёркивает любой нажатием, и список переписывается на
месте — новых сообщений в чате не прибавляется. Параллельно сеть подбирает к
каждому пункту товар продавца, открывшего показ в поиске, и показывает его
прямо в строке: «молоко — «Ферма», написать». Покупку человек оформляет сам у
продавца: мы приносим продавца к пункту, а не тратим чужие деньги.

Границы, намеренно узкие:
  * бот в группе ведёт ОДНО сообщение-список и правит его, а не плодит новые;
  * заказ сам собой не оформляется: кнопка ведёт к продавцу, решение за людьми;
  * подбор показывает только продавцов, включивших показ в поиске;
  * список принадлежит чату: вычеркнуть и дописать может любой участник, и это
    сознательно — семейный список общий.
"""
from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

MAX_ITEMS = 50
MAX_TEXT = 80
TITLE = "Список покупок"
CB = "fl:"               # кнопки списка
SWEEP_EVERY_S = 600      # как часто подбираем продавцов к пунктам
BATCH = 100


def parse_add(text: str) -> list[str]:
    """«+ молоко, хлеб» или «/add молоко» → пункты. ЧИСТАЯ.

    Пустой список — добавлять нечего: обычное сообщение в семейном чате списком
    не становится, иначе бот начнёт складывать в него всю переписку.
    """
    raw = (text or "").strip()
    for prefix in ("/add@", "/add", "+"):
        if raw.lower().startswith(prefix.lower()):
            raw = raw[len(prefix):]
            if prefix == "/add@":
                raw = raw.partition(" ")[2]
            break
    else:
        return []
    parts = [p.strip(" \t.;") for p in raw.replace("\n", ",").split(",")]
    return [p[:MAX_TEXT] for p in parts if p][:MAX_ITEMS]


def render(title: str, items: list[dict]) -> str:
    """Сам список (HTML). ЧИСТАЯ."""
    out = [f"🧺 <b>{html.escape(str(title or TITLE))}</b>"]
    if not items:
        out += ["", "Список пуст. Напишите «+ молоко» — и пункт появится здесь."]
        return "\n".join(out)
    out.append("")
    for it in items:
        mark = "✅" if it.get("done") else "▫️"
        line = f"{mark} {html.escape(str(it.get('text') or '')[:MAX_TEXT])}"
        if not it.get("done") and it.get("matched_shop"):
            line += f" · есть у «{html.escape(str(it['matched_shop'])[:24])}»"
        out.append(line)
    left = sum(1 for i in items if not i.get("done"))
    out += ["", f"Осталось: {left} из {len(items)}. Нажмите на пункт, когда купите."]
    return "\n".join(out)


def keyboard(items: list[dict]) -> dict:
    """Кнопки: вычеркнуть пункт и пойти к продавцу. ЧИСТАЯ."""
    rows: list[list[dict]] = []
    for it in items:
        if it.get("done"):
            continue
        row = [{"text": f"✔️ {str(it.get('text') or '')[:20]}",
                "callback_data": f"{CB}done:{int(it['id'])}"}]
        if it.get("matched_url"):
            row.append({"text": f"🛍 {str(it.get('matched_shop') or 'продавец')[:16]}",
                        "url": str(it["matched_url"])})
        rows.append(row)
        if len(rows) >= 20:
            break
    if any(i.get("done") for i in items):
        rows.append([{"text": "🧹 Убрать купленное", "callback_data": f"{CB}clear:0"}])
    return {"inline_keyboard": rows}


# ── хранение ────────────────────────────────────────────────────────────────

async def get_or_create(pool, chat_id: int, user_id: int | None = None) -> dict:
    row = await pool.fetchrow(
        """INSERT INTO family_lists(chat_id, created_by) VALUES($1,$2)
           ON CONFLICT (chat_id) DO UPDATE SET updated_at=now()
           RETURNING id, chat_id, title, message_id""",
        int(chat_id), int(user_id) if user_id else None)
    return dict(row)


async def items_of(pool, list_id: int) -> list[dict]:
    rows = await pool.fetch(
        """SELECT id, text, done, matched_product, matched_shop, matched_url
             FROM family_list_items WHERE list_id=$1 ORDER BY id""", int(list_id))
    return [dict(r) for r in rows]


async def add_items(pool, list_id: int, texts: list[str], user_id: int | None = None) -> int:
    """Дописать пункты. Возвращает, сколько легло в список."""
    have = int(await pool.fetchval(
        "SELECT COUNT(*) FROM family_list_items WHERE list_id=$1 AND NOT done",
        int(list_id)) or 0)
    added = 0
    for text in texts:
        if have + added >= MAX_ITEMS:
            break
        clean = str(text or "").strip()[:MAX_TEXT]
        if not clean:
            continue
        # Повтор не плодим: в списке и так «молоко» — второй строкой он не нужен.
        dup = await pool.fetchval(
            """SELECT 1 FROM family_list_items
                WHERE list_id=$1 AND NOT done AND lower(text)=lower($2)""",
            int(list_id), clean)
        if dup:
            continue
        await pool.execute(
            """INSERT INTO family_list_items(list_id, text, added_by) VALUES($1,$2,$3)""",
            int(list_id), clean, int(user_id) if user_id else None)
        added += 1
    return added


async def mark_done(pool, list_id: int, item_id: int) -> bool:
    row = await pool.fetchrow(
        """UPDATE family_list_items SET done=NOT done, updated_at=now()
            WHERE id=$1 AND list_id=$2 RETURNING id""", int(item_id), int(list_id))
    return row is not None


async def clear_done(pool, list_id: int) -> int:
    rows = await pool.fetch(
        "DELETE FROM family_list_items WHERE list_id=$1 AND done RETURNING id",
        int(list_id))
    return len(rows or [])


async def remember_message(pool, list_id: int, message_id: int) -> None:
    await pool.execute(
        "UPDATE family_lists SET message_id=$2, updated_at=now() WHERE id=$1",
        int(list_id), int(message_id))


async def by_chat(pool, chat_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT id, chat_id, title, message_id FROM family_lists WHERE chat_id=$1",
        int(chat_id))
    return dict(row) if row else None


# ── подбор продавцов ────────────────────────────────────────────────────────

async def match_item(pool, item: dict) -> dict | None:
    """Товар продавца сети под пункт списка. None — пока ни у кого нет."""
    from services import net_search
    q = net_search.parse(str(item.get("text") or ""))
    if not q.get("words"):
        return None
    found = await net_search.search(pool, q, limit=1)
    return found[0] if found else None


async def sweep(pool, limit: int = BATCH) -> dict:
    """Подобрать продавцов к пунктам, которым ещё не искали."""
    rows = await pool.fetch(
        """SELECT id, list_id, text FROM family_list_items
            WHERE NOT done AND (matched_at IS NULL OR matched_at < now() - interval '1 day')
            ORDER BY matched_at NULLS FIRST, id LIMIT $1""", int(limit))
    matched = 0
    for r in rows:
        item = dict(r)
        try:
            found = await match_item(pool, item)
        except Exception:
            log.warning("family_list: подбор не удался item=%s", item["id"], exc_info=True)
            continue
        if found and found.get("bot_username"):
            await pool.execute(
                """UPDATE family_list_items
                      SET matched_product=$2, matched_shop=$3, matched_url=$4,
                          matched_at=now(), updated_at=now()
                    WHERE id=$1""",
                int(item["id"]), int(found["id"]),
                str(found.get("shop") or found.get("bot_username") or "")[:60],
                f"https://t.me/{found['bot_username']}?start=net{int(found['id'])}")
            matched += 1
        else:
            await pool.execute(
                "UPDATE family_list_items SET matched_at=now() WHERE id=$1", int(item["id"]))
    return {"checked": len(rows or []), "matched": matched}


async def run(pool, bot=None) -> None:
    """Фоновый подбор продавцов к пунктам списков."""
    import asyncio
    log.info("family_list: starting")
    while True:
        try:
            await sweep(pool)
        except Exception:
            log.exception("family_list: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)
