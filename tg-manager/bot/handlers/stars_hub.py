"""Stars Hub — Telegram Stars Yield Optimizer UI."""

from __future__ import annotations

import html as _html

import logging
from aiogram import Router, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
import asyncpg

from bot.callbacks import BmCb, StarsCb
from bot.utils.picker_cap import cap_slice as _cap, cap_note_button as _cap_note
from bot.states import StarsExperimentFSM
from database import db
from services import stars_optimizer
from bot.utils.op_helpers import safe_answer, terminal_kb, cancel_kb

log = logging.getLogger(__name__)

router = Router()


# ── Content types ─────────────────────────────────────────────────────────────

CONTENT_TYPES = {
    "message":      "💬 Сообщение",
    "media":        "📸 Медиа",
    "subscription": "🔔 Подписка",
    "gift":         "🎁 Подарок",
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def _back_btn() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0))
    return kb


def _main_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="📊 Дашборд", callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0))
    kb.button(text="🧪 Эксперименты", callback_data=StarsCb(action="list_experiments", experiment_id=0, bot_id=0))
    kb.button(text="➕ Новый A/B тест", callback_data=StarsCb(action="create_start", experiment_id=0, bot_id=0))
    kb.button(text="💡 Рекомендации", callback_data=StarsCb(action="recommendations", experiment_id=0, bot_id=0))
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    kb.adjust(1)
    return kb


# ── Dashboard ─────────────────────────────────────────────────────────────────

@router.callback_query(StarsCb.filter(F.action == "menu"))
@router.callback_query(StarsCb.filter(F.action == "dashboard"))
async def cb_dashboard(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    uid = callback.from_user.id

    try:
        # Revenue last 30 days
        revenue_row = await pool.fetchrow(
            """
            SELECT COALESCE(SUM(stars_amount), 0) AS total,
                   COALESCE(AVG(stars_amount), 0) AS avg_price
            FROM stars_transactions
            WHERE user_id = $1
              AND created_at >= NOW() - INTERVAL '30 days'
            """,
            uid,
        )
        total_stars = int(revenue_row["total"]) if revenue_row else 0
        avg_price = round(float(revenue_row["avg_price"]), 1) if revenue_row else 0.0

        # Top-3 content by conversion rate (from completed experiments)
        top_rows = await pool.fetch(
            """
            SELECT name,
                   CASE WHEN winner = 'a' THEN conversions_a::float / NULLIF(impressions_a, 0)
                        WHEN winner = 'b' THEN conversions_b::float / NULLIF(impressions_b, 0)
                        ELSE GREATEST(
                            conversions_a::float / NULLIF(impressions_a, 0),
                            conversions_b::float / NULLIF(impressions_b, 0)
                        )
                   END AS best_cr
            FROM stars_experiments
            WHERE owner_id = $1
            ORDER BY best_cr DESC NULLS LAST
            LIMIT 3
            """,
            uid,
        )

        top_text = ""
        for i, r in enumerate(top_rows, 1):
            cr = round((r["best_cr"] or 0) * 100, 1)
            top_text += f"\n  {i}. <b>{r['name']}</b> — CR {cr}%"

        # Active experiments count
        active_count = await pool.fetchval(
            "SELECT COUNT(*) FROM stars_experiments WHERE owner_id = $1 AND status = 'active'",
            uid,
        )

        text = (
            "⭐ <b>Звёзды: оптимизация дохода</b>\n\n"
            f"📅 Доход за 30 дней: <b>{total_stars} Stars</b>\n"
            f"📊 Средняя цена: <b>{avg_price} Stars</b>\n"
            f"🧪 Активных экспериментов: <b>{active_count}</b>\n"
        )
        if top_text:
            text += f"\n🏆 Топ контент по конверсии:{top_text}\n"

        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=_main_kb().as_markup())
    except Exception as e:
        log.error("stars_hub cb_dashboard: %s", e)
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=BmCb(action="growth"))
        await callback.message.edit_text(
            "⭐ <b>Звёзды: оптимизация дохода</b>\n\n"
            "⚠️ Модуль недоступен — таблицы не созданы в базе данных.\n\n"
            "Администратору необходимо применить миграцию <code>schema_v118.sql</code>.",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )


# ── List experiments ──────────────────────────────────────────────────────────

@router.callback_query(StarsCb.filter(F.action == "list_experiments"))
async def cb_list_experiments(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    uid = callback.from_user.id

    try:
        rows = await pool.fetch(
            """
            SELECT id, name, status, winner, price_a, price_b,
                   impressions_a, impressions_b, conversions_a, conversions_b
            FROM stars_experiments
            WHERE owner_id = $1
            ORDER BY created_at DESC
            LIMIT 30
            """,
            uid,
        )
    except Exception as e:
        log.error("stars_hub cb_list_experiments: %s", e)
        await callback.message.edit_text(
            "🧪 <b>Эксперименты</b>\n\n"
            "⚠️ Таблицы не созданы. Применить <code>schema_v118.sql</code>.",
            parse_mode="HTML",
            reply_markup=_back_btn().as_markup(),
        )
        return

    kb = InlineKeyboardBuilder()
    if not rows:
        text = "🧪 <b>Эксперименты</b>\n\nУ вас ещё нет A/B тестов. Создайте первый!"
    else:
        text = "🧪 <b>Ваши A/B эксперименты</b>\n\nВыберите для просмотра деталей:"
        for r in rows:
            status_icon = {"active": "🟢", "paused": "⏸", "completed": "✅"}.get(r["status"], "❓")
            winner_str = f" [{'A' if r['winner'] == 'a' else 'B'} победил]" if r["winner"] else ""
            label = f"{status_icon} {r['name']} ({r['price_a']}★ vs {r['price_b']}★){winner_str}"
            kb.button(
                text=label,
                callback_data=StarsCb(action="detail", experiment_id=r["id"], bot_id=0),
            )
    kb.button(text="➕ Новый тест", callback_data=StarsCb(action="create_start", experiment_id=0, bot_id=0))
    kb.button(text="◀️ Меню звёзд", callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0))
    kb.adjust(1)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb.as_markup())


# ── Experiment detail ─────────────────────────────────────────────────────────

@router.callback_query(StarsCb.filter(F.action == "detail"))
async def cb_detail(callback: CallbackQuery, callback_data: StarsCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    exp_id = callback_data.experiment_id

    # exp_id из callback_data — сторона клиента. Без owner_id экран отдавал
    # чужой эксперимент целиком, вместе с выручкой в Stars.
    row = await pool.fetchrow(
        "SELECT * FROM stars_experiments WHERE id = $1 AND owner_id = $2",
        exp_id, callback.from_user.id,
    )
    if not row:
        await callback.answer("Эксперимент не найден", show_alert=True)
        return

    # Процент покупок и достоверность берём ОДНОЙ дверью с мини-аппом и
    # движком (`stars_optimizer.experiment_verdict`, только чтение). Своим
    # кодом здесь считалось по ПОКАЗАМ: человек, зашедший за покупкой пять
    # раз, давал ветке пять «испытаний», и бот показывал владельцу процент,
    # отличный от того, что по тем же данным показывал мини-апп.
    try:
        verdict = await stars_optimizer.experiment_verdict(pool, row)
    except Exception as e:  # дверь недоступна — карточку всё равно показываем
        log.error("stars_hub verdict exp=%s: %s", exp_id, e)
        verdict = {}
    by_people = verdict.get("basis") == "people"
    base_a = verdict.get("base_a", row["impressions_a"]) or 0
    base_b = verdict.get("base_b", row["impressions_b"]) or 0
    hit_a = verdict.get("hit_a", row["conversions_a"]) or 0
    hit_b = verdict.get("hit_b", row["conversions_b"]) or 0
    cr_a = round((verdict.get("cr_a") or 0) * 100, 1)
    cr_b = round((verdict.get("cr_b") or 0) * 100, 1)
    base_label = "Увидели человек" if by_people else "Показов"
    basis_note = ("\n\nСчитаем по людям: повторные заходы одного человека — "
                  "один голос."
                  if by_people else
                  "\n\nЭтот тест старше журнала по людям, поэтому счёт идёт "
                  "по показам: один человек мог увидеть цену несколько раз.")

    status_label = {"active": "🟢 Активен", "paused": "⏸ Приостановлен", "completed": "✅ Завершён"}.get(
        row["status"], row["status"]
    )
    winner_str = ""
    if row["winner"]:
        wl = "A" if row["winner"] == "a" else "B"
        winner_str = f"\n🏆 Победитель: вариант <b>{wl}</b>"

    sig_str = ""
    p_val = verdict.get("p_value", row["significance"])
    if p_val is not None:
        # «p-value» владельцу ничего не говорит — пишем словами.
        sig_str = ("\n📐 Вероятность, что разница случайна: "
                   f"<b>{round(p_val * 100, 1)}%</b>")
        if not verdict.get("enough_data", True):
            need = verdict.get("need_per_arm", 0)
            unit = "человек" if by_people else "показов"
            sig_str += (f"\n⏳ Данных пока мало: вывод делается "
                        f"от {need} {unit} на каждую цену")

    text = (
        f"🧪 <b>{row['name']}</b>\n\n"
        f"Тип контента: {CONTENT_TYPES.get(row['content_type'], row['content_type'])}\n"
        f"Статус: {status_label}\n"
        f"\n<b>Цена A</b> — {row['price_a']} ⭐\n"
        f"  {base_label}: {base_a} | Купили: {hit_a}\n"
        f"  Покупают: <b>{cr_a}%</b> | Принесла: {row['revenue_a']} ⭐\n"
        f"\n<b>Цена B</b> — {row['price_b']} ⭐\n"
        f"  {base_label}: {base_b} | Купили: {hit_b}\n"
        f"  Покупают: <b>{cr_b}%</b> | Принесла: {row['revenue_b']} ⭐"
        f"{sig_str}{winner_str}{basis_note}"
    )

    kb = InlineKeyboardBuilder()
    if row["status"] == "active":
        kb.button(
            text="📊 Пересчитать",
            callback_data=StarsCb(action="evaluate", experiment_id=exp_id, bot_id=0),
        )
        kb.button(
            text="⏸ Приостановить",
            callback_data=StarsCb(action="pause", experiment_id=exp_id, bot_id=0),
        )
    elif row["status"] == "paused":
        kb.button(
            text="▶️ Возобновить",
            callback_data=StarsCb(action="resume", experiment_id=exp_id, bot_id=0),
        )
    kb.button(
        text="🗑 Удалить",
        callback_data=StarsCb(action="delete_confirm", experiment_id=exp_id, bot_id=0),
    )
    kb.button(
        text="◀️ Список",
        callback_data=StarsCb(action="list_experiments", experiment_id=0, bot_id=0),
    )
    kb.adjust(1)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb.as_markup())


# ── Evaluate (manual re-check) ────────────────────────────────────────────────

async def _owns_experiment(pool: asyncpg.Pool, exp_id: int, uid: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT 1 FROM stars_experiments WHERE id = $1 AND owner_id = $2", exp_id, uid))


@router.callback_query(StarsCb.filter(F.action == "evaluate"))
async def cb_evaluate(callback: CallbackQuery, callback_data: StarsCb, pool: asyncpg.Pool) -> None:
    # experiment_id приходит из callback_data — его пишет клиент. Без проверки
    # владельца любой считал (и завершал) чужой эксперимент по подобранному id.
    if not await _owns_experiment(pool, callback_data.experiment_id, callback.from_user.id):
        await callback.answer("Эксперимент не найден.", show_alert=True)
        return
    # Answer immediately to avoid Telegram timeout; show result via alert
    result = await stars_optimizer.evaluate_experiment(pool, callback_data.experiment_id)
    p = round(result.get("p_value", 1.0), 4)
    cr_a = round(result.get("cr_a", 0) * 100, 1)
    cr_b = round(result.get("cr_b", 0) * 100, 1)
    winner = result.get("winner")
    if winner:
        wl = "A" if winner == "a" else "B"
        msg = f"✅ Победитель — вариант {wl}! CR-A: {cr_a}%, CR-B: {cr_b}%, p={p}"
    else:
        msg = f"📊 Данных пока недостаточно. CR-A: {cr_a}%, CR-B: {cr_b}%, p={p}"
    await callback.answer(msg, show_alert=True)
    # refresh detail view
    from types import SimpleNamespace
    await cb_detail(callback, SimpleNamespace(experiment_id=callback_data.experiment_id, bot_id=0), pool)


# ── Pause / Resume ────────────────────────────────────────────────────────────

@router.callback_query(StarsCb.filter(F.action == "pause"))
async def cb_pause(callback: CallbackQuery, callback_data: StarsCb, pool: asyncpg.Pool) -> None:
    await pool.execute(
        "UPDATE stars_experiments SET status = 'paused' WHERE id = $1 AND owner_id = $2",
        callback_data.experiment_id, callback.from_user.id,
    )
    await callback.answer("Эксперимент приостановлен", show_alert=False)
    from types import SimpleNamespace
    await cb_detail(callback, SimpleNamespace(experiment_id=callback_data.experiment_id, bot_id=0), pool)


@router.callback_query(StarsCb.filter(F.action == "resume"))
async def cb_resume(callback: CallbackQuery, callback_data: StarsCb, pool: asyncpg.Pool) -> None:
    await pool.execute(
        "UPDATE stars_experiments SET status = 'active' WHERE id = $1 AND owner_id = $2",
        callback_data.experiment_id, callback.from_user.id,
    )
    await callback.answer("Эксперимент возобновлён", show_alert=False)
    from types import SimpleNamespace
    await cb_detail(callback, SimpleNamespace(experiment_id=callback_data.experiment_id, bot_id=0), pool)


# ── Delete ────────────────────────────────────────────────────────────────────

@router.callback_query(StarsCb.filter(F.action == "delete_confirm"))
async def cb_delete_confirm(callback: CallbackQuery, callback_data: StarsCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    row = await pool.fetchrow(
        "SELECT name FROM stars_experiments WHERE id = $1 AND owner_id = $2",
        callback_data.experiment_id, callback.from_user.id)
    if not row:
        await callback.message.edit_text("Эксперимент не найден.", reply_markup=terminal_kb())
        return
    name = _html.escape(row["name"] or "")
    kb = InlineKeyboardBuilder()
    kb.button(
        text="🗑 Да, удалить",
        callback_data=StarsCb(action="delete_do", experiment_id=callback_data.experiment_id, bot_id=0),
    )
    kb.button(
        text="◀️ Отмена",
        callback_data=StarsCb(action="detail", experiment_id=callback_data.experiment_id, bot_id=0),
    )
    kb.adjust(1)
    await callback.message.edit_text(
        f"⚠️ Удалить эксперимент <b>{name}</b>?\nВсе данные будут потеряны.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(StarsCb.filter(F.action == "delete_do"))
async def cb_delete_do(callback: CallbackQuery, callback_data: StarsCb, pool: asyncpg.Pool) -> None:
    # Только свой: id из callback_data подделывается клиентом.
    await pool.execute("DELETE FROM stars_experiments WHERE id = $1 AND owner_id = $2",
                       callback_data.experiment_id, callback.from_user.id)
    await callback.answer("Удалено", show_alert=False)
    # go back to list
    from types import SimpleNamespace
    await cb_list_experiments(callback, pool)


# ── Recommendations ───────────────────────────────────────────────────────────

@router.callback_query(StarsCb.filter(F.action == "recommendations"))
async def cb_recommendations(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    uid = callback.from_user.id

    # Get the first bot of the user for context (recommendations are per-owner).
    # managed_bots использует added_by (не owner_id); stars_experiments.bot_id хранит
    # telegram bot_id, поэтому выбираем bot_id, а не внутренний serial id.
    bot_row = await pool.fetchrow("SELECT bot_id FROM managed_bots WHERE added_by = $1 LIMIT 1", uid)
    bot_id = bot_row["bot_id"] if bot_row else 0

    recs = await stars_optimizer.get_recommendations(pool, bot_id, uid)
    text = "💡 <b>Рекомендации по ценообразованию</b>\n\n" + "\n\n".join(recs)

    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Меню звёзд", callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0))
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb.as_markup())


# ── Create experiment FSM ─────────────────────────────────────────────────────

@router.callback_query(StarsCb.filter(F.action == "create_start"))
async def cb_create_start(callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    uid = callback.from_user.id
    bots = await db.get_bots(pool, uid)

    if not bots:
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0))
        await callback.message.edit_text(
            "⚠️ У вас нет добавленных ботов. Сначала добавьте бота.",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
        return

    kb = InlineKeyboardBuilder()
    _shown = _cap(bots)
    for b in _shown:
        label = f"@{b['username']}" if b.get("username") else b.get("first_name", "Bot")
        kb.button(
            text=f"🤖 {label}",
            callback_data=StarsCb(action="create_pick_bot", experiment_id=0, bot_id=b["id"]),
        )
    _cap_note(kb, bots, _shown, what="bot")
    kb.button(text="◀️ Отмена", callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0))
    kb.adjust(1)
    await state.set_state(StarsExperimentFSM.choosing_bot)
    await callback.message.edit_text(
        "🧪 <b>Новый A/B эксперимент</b>\n\nШаг 1/5 — Выберите бота:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(StarsCb.filter(F.action == "create_pick_bot"))
async def cb_create_pick_bot(callback: CallbackQuery, callback_data: StarsCb, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.update_data(bot_id=callback_data.bot_id)
    await state.set_state(StarsExperimentFSM.waiting_name)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Отмена", callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0))
    await callback.message.edit_text(
        "🧪 <b>Новый A/B эксперимент</b>\n\nШаг 2/5 — Введите название эксперимента:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(StarsExperimentFSM.waiting_name)
async def fsm_waiting_name(message: Message, state: FSMContext) -> None:
    name = message.text.strip() if message.text else ""
    if not name or len(name) > 128:
        await message.answer("⚠️ Название должно быть от 1 до 128 символов. Попробуйте снова.", reply_markup=terminal_kb())
        return
    await state.update_data(name=name)
    await state.set_state(StarsExperimentFSM.waiting_ctype)

    kb = InlineKeyboardBuilder()
    for ctype, label in CONTENT_TYPES.items():
        kb.button(
            text=label,
            callback_data=StarsCb(
                action=f"create_ctype_{ctype}",
                experiment_id=0,
                bot_id=0,
            ),
        )
    kb.adjust(2)
    await message.answer(
        "🧪 Шаг 3/5 — Выберите тип контента:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("strs:create_ctype_"), StateFilter(StarsExperimentFSM.waiting_ctype))
async def cb_create_ctype(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    # Extract ctype from callback data string
    raw = callback.data  # e.g. "strs:create_ctype_message:0:0"
    parts = raw.split(":")
    action_part = parts[1]  # "create_ctype_message"
    ctype = action_part.replace("create_ctype_", "")

    if ctype not in CONTENT_TYPES:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return
    await state.update_data(content_type=ctype)
    await state.set_state(StarsExperimentFSM.waiting_price_a)
    await callback.message.edit_text(
        f"🧪 Шаг 4/5 — Введите цену <b>варианта A</b> в Stars (число):",
        parse_mode="HTML", reply_markup=cancel_kb(),
    )


@router.message(StarsExperimentFSM.waiting_price_a)
async def fsm_waiting_price_a(message: Message, state: FSMContext) -> None:
    text = message.text.strip() if message.text else ""
    if not text.isdigit() or int(text) < 1:
        await message.answer("⚠️ Введите целое положительное число Stars.", reply_markup=cancel_kb())
        return
    await state.update_data(price_a=int(text))
    await state.set_state(StarsExperimentFSM.waiting_price_b)
    await message.answer(
        "🧪 Шаг 5/5 — Введите цену <b>варианта B</b> в Stars (число):",
        parse_mode="HTML", reply_markup=cancel_kb(),
    )


@router.message(StarsExperimentFSM.waiting_price_b)
async def fsm_waiting_price_b(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    text = message.text.strip() if message.text else ""
    if not text.isdigit() or int(text) < 1:
        await message.answer("⚠️ Введите целое положительное число Stars.", reply_markup=cancel_kb())
        return
    data = await state.get_data()
    price_b = int(text)
    price_a = data["price_a"]
    if price_a == price_b:
        await message.answer("⚠️ Цены A и B должны быть разными. Введите другую цену.", reply_markup=cancel_kb())
        return

    exp = await stars_optimizer.create_experiment(
        pool=pool,
        bot_id=data["bot_id"],
        owner_id=message.from_user.id,
        name=data["name"],
        content_type=data["content_type"],
        price_a=price_a,
        price_b=price_b,
    )
    await state.clear()

    kb = InlineKeyboardBuilder()
    kb.button(
        text="🔍 Детали",
        callback_data=StarsCb(action="detail", experiment_id=exp.id, bot_id=0),
    )
    kb.button(
        text="◀️ Меню звёзд",
        callback_data=StarsCb(action="dashboard", experiment_id=0, bot_id=0),
    )
    kb.adjust(1)
    await message.answer(
        f"✅ <b>Эксперимент создан!</b>\n\n"
        f"Название: <b>{_html.escape(str(exp.name))}</b>\n"
        f"Вариант A: <b>{exp.price_a} Stars</b>\n"
        f"Вариант B: <b>{exp.price_b} Stars</b>\n\n"
        f"Используйте API record_impression / record_conversion для сбора данных.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )
