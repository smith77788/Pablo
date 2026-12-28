"""Исполнители семейства «самопиар»: рассылка о себе по своим чатам (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg

from services import outcome_codes as _outcomes


def _blast_final_status(ok_count: int, total: int, cancelled: bool) -> str:
    """Честный статус рассылки: «выполнено» только если хоть кто-то её получил.

    Получатели, заблокировавшие бота или удалённые, идут в «пропущено», а не в
    «ошибки» — это верно: они недостижимы НАВСЕГДА, повтор бессмысленен, и на
    предохранитель флота это не тянет. Но из-за этого рассылка, которую не
    получил НИКТО, возвращала зелёное «done»: в счётчиках честное «✅ 0/3», а
    бейдж операции — «выполнено». Ровно тот молчаливый итог, который продукт
    ловит в других местах. Пустая рассылка (целей не было) остаётся «done» —
    делать было нечего.
    """
    if cancelled:
        return "cancelled"
    if total > 0 and ok_count == 0:
        return "failed"
    return "done"


async def _exec_self_promo_blast(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Рассылка self-promo шаблона подписчикам управляемых ботов.
    params: {template_id: int}
    """
    import html as _html

    template_id = params.get("template_id")
    if not template_id:
        return {"status": "failed", "summary": "⚠️ template_id не указан"}

    try:
        tpl = await pool.fetchrow(
            "SELECT id, title, content, cta_text, cta_url, add_referral FROM self_promo_templates "
            "WHERE id=$1 AND is_active=TRUE AND (owner_id=$2 OR owner_id IS NULL)",
            int(template_id), owner_id,
        )
    except Exception as exc:
        return {"status": "failed", "summary": f"⚠️ Ошибка получения шаблона: {exc}"}

    if not tpl:
        return {"status": "failed", "summary": "⚠️ Шаблон не найден или неактивен"}

    # Правильная реф-ссылка на системного бота (а не хардкод @BotMotherBot из сидов).
    correct_link = None
    try:
        from database import db as _db
        me = await bot.get_me()
        code = await _db.get_or_create_referral_code(pool, owner_id)
        if me and me.username:
            correct_link = f"https://t.me/{me.username}?start={code}"
    except Exception as exc:
        _w.log.warning("self_promo_blast: не удалось построить реф-ссылку: %s", exc)

    def _fix_link(s):
        """Заменить хардкод-ссылки на BotMother на реальную реф-ссылку бота."""
        if not s or not correct_link:
            return s
        import re as _re
        return _re.sub(
            r"https?://t\.me/(?:BotMotherBot|botmother_bot|BotMother)\b[^\s\"<]*",
            correct_link, s, flags=_re.IGNORECASE,
        )

    content = _fix_link(tpl["content"])
    cta_url = _fix_link(tpl["cta_url"])
    # Если в шаблоне вообще нет ссылки — добавим реальную реф-ссылку как CTA,
    # но ТОЛЬКО когда шаблон этого просит. Столбец `add_referral` существовал с
    # самого начала (бот его и показывает, и уважает), а здесь не читался
    # вовсе: выключенный в боте флаг рассылка из мини-аппа переворачивала.
    if not cta_url and correct_link and tpl["add_referral"]:
        cta_url = correct_link

    # Build message text
    text_parts = []
    if content:
        text_parts.append(content)
    if tpl["cta_text"] and cta_url:
        text_parts.append(f'\n<a href="{_html.escape(cta_url)}">{_html.escape(tpl["cta_text"])}</a>')
    elif tpl["cta_text"]:
        text_parts.append(f"\n{_html.escape(tpl['cta_text'])}")
    elif cta_url:
        text_parts.append(f"\n{_html.escape(cta_url)}")
    message_text = "\n".join(text_parts) or tpl["title"] or "Promo"

    # Get all active bot_users across owner's bots
    try:
        users = await pool.fetch(
            """SELECT bu.user_id, bu.bot_id, mb.token
               FROM bot_users bu
               JOIN managed_bots mb ON mb.bot_id = bu.bot_id
               WHERE mb.added_by = $1 AND bu.is_active = TRUE AND mb.is_active = TRUE
               AND mb.token IS NOT NULL
               ORDER BY bu.user_id
               LIMIT 1000""",
            owner_id,
        )
    except Exception as exc:
        return {"status": "failed", "summary": f"⚠️ Ошибка получения подписчиков: {exc}"}

    if not users:
        return {"status": "done", "summary": "📢 Нет активных подписчиков для рассылки"}

    total = len(users)
    await _w._safe_execute(
            pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

    ok_count = 0
    fail_count = 0
    skip_count = 0
    cancelled = False
    # Group by bot_token to use the correct bot for each user
    token_cache: dict[int, _w.Bot] = {}

    # Повтор операции (автоматический после сбоя, сброс зависшей, ручной)
    # поднимает исполнителя заново с done_items=0 и ведёт по ВСЕМУ списку
    # подписчиков сначала. Без журнала целей человек получал промо-сообщение
    # второй раз — при том что оно и с первого раза на грани терпения, а
    # повторная отправка тому, кто уже заблокировал бота, вдобавок копит отказы.
    async def _log_user(step: int, key: str, status: str, msg: str = "") -> None:
        await _w._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6)",
            op_id, step, key, status, (_jm := msg or None), _outcomes.infer(status, _jm),
            log_ctx=f"[self_promo_log op={op_id}]",
        )

    _settled = await _w.settled_targets(pool, op_id)
    if _settled:
        _w.log.info("self_promo_blast op=%d: повтор — по %d подписчикам вопрос уже закрыт",
                 op_id, len(_settled))

    for idx, row in enumerate(users):
        if await _w._is_cancelled(pool, op_id):
            cancelled = True
            break
        user_id = row["user_id"]
        bot_id = row["bot_id"]
        token = row["token"]
        _key = f"{bot_id}:{user_id}"

        _prev = _settled.get(_key)
        if _prev:
            if _prev == "ok":
                ok_count += 1
            else:
                skip_count += 1
            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue

        try:
            if bot_id not in token_cache:
                from aiogram import Bot as _Bot

                # managed_bots.token хранится зашифрованным, а запрос выше —
                # сырой (JOIN с bot_users, мимо db.fetch_bots, которая
                # расшифровывает). aiogram на шифротексте бросает
                # TokenValidationError, и вся рассылка падала на первом боте.
                # Passthrough для старых незашифрованных строк.
                from services.token_vault import decrypt_token as _dt_tok

                token_cache[bot_id] = _Bot(token=_dt_tok(token or ""))
            _b = token_cache[bot_id]
            await _b.send_message(user_id, message_text, parse_mode="HTML")
            ok_count += 1
            await _log_user(idx, _key, "ok")
        except Exception as exc:
            exc_s = str(exc).lower()
            if "blocked" in exc_s or "deactivated" in exc_s or "not found" in exc_s:
                try:
                    await pool.execute(
                        "UPDATE bot_users SET is_active=FALSE WHERE user_id=$1 AND bot_id=$2",
                        user_id, bot_id,
                    )
                except Exception as e:
                    _w.log_exc_swallow(_w.log, f"self_promo_blast: deactivate bot_user failed for user={user_id} bot={bot_id}: {e}")
                # Получатель недостижим НАВСЕГДА (заблокировал бота, удалён).
                # Это не наш сбой и не повод пытаться снова на повторе.
                skip_count += 1
                await _log_user(idx, _key, "skip", str(exc)[:200])
            else:
                fail_count += 1
                await _log_user(idx, _key, "error", str(exc)[:200])

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx % 20 == 0 and idx > 0:
            await asyncio.sleep(1)  # rate limit

    # Close bot instances
    for _b in token_cache.values():
        try:
            await _b.session.close()
        except Exception as e:
            _w.log_exc_swallow(_w.log, f"self_promo_blast: close bot session failed: {e}")

    await _w._safe_execute(
            pool,
        "UPDATE self_promo_templates SET use_count = COALESCE(use_count,0)+1 "
        "WHERE id=$1 AND (owner_id=$2 OR owner_id IS NULL)",
        int(template_id), owner_id,
    )
    # Отмена возвращалась как «done»: операция выходила из цикла по break и
    # рапортовала успех, хотя владелец её остановил.
    _skip_note = f" 🔒 {skip_count}" if skip_count else ""
    _status = _w._blast_final_status(ok_count, total, cancelled)
    _why = ""
    if _status == "failed":
        _why = " — сообщение не получил никто"
        if skip_count:
            _why += f": {skip_count} заблокировали бота или удалены (исключены из рассылки)"
    return {
        "status": _status,
        "ok": ok_count,
        "fail": fail_count,
        "skipped": skip_count,
        "total": total,
        "summary": (("🛑 Остановлено. " if cancelled else "📢 Self-promo рассылка: ")
                    + f"✅ {ok_count}/{total}"
                    + (f" ❌ {fail_count}" if fail_count else "") + _skip_note + _why),
    }


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
