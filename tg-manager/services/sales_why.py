"""Тест-чат с объяснением: почему менеджер ответил именно так.

Владелец пишет в тест-чат как клиент и под каждым ответом видит, откуда он
взялся: передача человеку (тема владельца или слово-триггер), шаблон или
ответ базы знаний без ИИ, ответ ИИ с опорой на вопрос из базы, товары из
прайса, исправленная цена. Ход тот же, что у живого клиента (handle_incoming),
только ничего не пишется в диалоги и заказы. Так видно, что поправить: базу
знаний, прайс, темы или пример ответа.
"""
from __future__ import annotations

from services import bot_sales_persona as bsp


def _money(cents: int, currency: str) -> str:
    return bsp.format_price(int(cents), currency)


def ai_lines(meta: dict, persona: dict) -> list[str]:
    """Что сказать про ход модели по её отметкам (generate_reply). ЧИСТАЯ."""
    meta = meta or {}
    out = []
    if meta.get("privacy_blocked") or meta.get("ai_down") == "privacy":
        return ["⚠️ Локальная модель недоступна. Для этого ответа внешняя модель не вызывалась; использована резервная фраза."]
    if meta.get("ai_down"):
        out.append("⚠️ ИИ не ответил (" + ("лимит тарифа" if meta["ai_down"] == "limit" else "ошибка")
                   + "): живому клиенту бот передал бы диалог вам.")
        return out
    out.append("🤖 Ответил ИИ" + (f" ({meta['model']})" if meta.get("model") else "") + ".")
    g, detail = meta.get("guard"), meta.get("guard_detail") or ""
    if g == "injection":
        out.append("🛡 Сообщение похоже на попытку переписать правила бота: ИИ напомнили держаться прайса и правил.")
    elif g == "leak":
        out.append("🛡 В ответе ИИ оказалось похожее на данные сервера или вывод команды"
                   + (f" ({detail})" if detail else "")
                   + ": клиент получил бы нейтральный отказ.")
    elif g in ("price", "discount"):
        what = "цену не из прайса" if g == "price" else "скидку больше разрешённой"
        out.append(("⛔ ИИ дважды назвал " if meta.get("blocked") else "✏️ ИИ сначала назвал ")
                   + what + (f" ({detail})" if detail else "")
                   + (": клиент получил бы запасной ответ." if meta.get("blocked")
                      else ", проверка заставила исправить."))
    return out


async def explain(pool, persona: dict, text: str, history: list[dict] | None) -> dict:
    """{reply, why: [строки]} для тест-чата."""
    why: list[str] = []
    acts = bsp.detect_actions(text, persona)
    if acts["handoff"]:
        from services import sales_topics
        if acts.get("topic"):
            why.append(f"🙋 Тема «{sales_topics.label(acts['topic'])}» отмечена как ваша: "
                       "бот передаёт клиента вам и не зовёт ИИ.")
        else:
            why.append("🙋 Сработало слово-триггер передачи человеку: бот передаёт клиента вам.")
        return {"reply": persona.get("handoff_message") or bsp.HANDOFF_DEFAULT,
                "why": why}
    if not bsp.is_within_hours(persona) and (persona.get("offhours_message") or "").strip():
        why.append("🌙 Сейчас нерабочее время: живой клиент получил бы ваш текст для нерабочих "
                   "часов. Ниже ответ, как в рабочее время.")
    hist = [{"role": t["role"], "content": str(t["content"])[:2000]}
            for t in (history or [])[-20:]
            if isinstance(t, dict) and t.get("role") in ("user", "assistant") and t.get("content")]
    # Номер с ошибкой — как у живого клиента (handle_incoming): «911» или
    # «704938385950» в ответ на просьбу о телефоне получают переспрос без ИИ.
    # Раньше тест-чат отдавал такие сообщения модели, и проверить переспрос
    # можно было только на живом аккаунте.
    from services import sales_contact
    if (persona.get("can_take_orders", True) and not acts.get("phone")
            and (acts.get("phone_bad") or (sales_contact.looks_like_number(text)
                                           and bsp.asked_for_phone({"history": hist})))):
        why.append("☎️ Номер с ошибкой: бот вежливо просит прислать телефон полностью, "
                   "без ИИ.")
        return {"reply": sales_contact.BAD_PHONE_NOTE, "why": why}
    pid = persona["id"]
    faqs = await bsp.list_faq(pool, pid, active_only=True)
    from services import sales_cheap
    cheap = sales_cheap.answer_without_model(persona, text, faqs,
                                             prefix=bsp.greeting_prefix(persona))
    if cheap:
        why.append("⚡ Без ИИ: " + ("приветствие или спасибо, ответ по шаблону."
                                    if cheap[1] == "template"
                                    else "вопрос точно совпал с ответом из базы знаний."))
        return {"reply": cheap[0], "why": why}
    products = await bsp.list_products(pool, pid, active_only=True)
    dialog = {"history": hist, "customer_name": "", "greet_hint": bsp.greeting_prefix(persona)}
    matched = bsp.match_faq(text, faqs)
    if matched:
        dialog["faq_hint"] = (matched.get("answer") or "").strip()
    from services import ai_gateway
    local = ai_gateway.dialog_ai_allowed()
    dialog["kb_posts"] = await bsp.load_posts_knowledge(pool, persona.get("owner_id"), text) if local else ""
    reply = await bsp.generate_reply(
        persona, products, dialog, text, faqs, await bsp.list_examples(pool, pid) if local else None,
        await bsp.list_delivery(pool, pid, active_only=True),
        await bsp.list_promos(pool, pid, active_only=True))
    meta = dialog.get("_ai_meta") or {}
    why += ai_lines(meta, persona)
    if meta.get("privacy_blocked") or meta.get("ai_down") == "privacy":
        return {"reply": reply, "why": why}
    if sales_contact.promises_handoff(reply):
        # Живому клиенту такое обещание становится настоящей передачей
        # (handle_incoming): иначе клиент ждал бы человека, которого не звали.
        why.append("🙋 В ответе обещание позвать человека: живому клиенту бот передал бы "
                   "диалог вам и дальше в этом чате молчал бы.")
    if matched:
        why.append(f"📚 Опирался на вопрос из базы знаний: «{(matched.get('question') or '')[:80]}».")
    if dialog.get("kb_posts"):
        why.append("📰 Подмешаны ваши посты из канала по этой теме.")
    from services import sales_guard
    named = sales_guard.mentioned_products(products, reply)[:3]
    if named:
        cur = persona.get("currency") or "USD"
        why.append("🏷 Из прайса: " + ", ".join(
            f"{p.get('name')} — {_money(int(p.get('price_cents') or 0), p.get('currency') or cur)}"
            for p in named) + ".")
    if not matched and not named:
        why.append("💡 В базе знаний нет ответа на этот вопрос: добавьте его, и бот будет "
                   "отвечать вашими словами без ИИ.")
    return {"reply": reply, "why": why}
