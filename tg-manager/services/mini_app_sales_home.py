"""Главный экран продаж, команда и база знаний — маршруты мини-аппа.

Раньше команда продаж и Куратор знаний жили только в скрытых командах бота
(/team, /knowledge): в меню их нет, и владелец о них не узнавал. Здесь те же
сервисы (services/sales_team, services/sales_curator) открыты экранам
мини-аппа. Права проверяют сами сервисы: владелец или его администратор.
"""
from __future__ import annotations

from aiohttp import web

KB_PAGE = 20


def setup_routes(app: web.Application, pool) -> None:
    from services import sales_curator as _cur
    from services import sales_home as _sh
    from services import sales_market as _mk
    from services import sales_team as _st
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err,
        _get_uid,
        _json_resp,
        _resolve_bot_username,
        log,
    )

    async def _body(request):
        try:
            d = await request.json()
        except Exception:
            return None
        return d if isinstance(d, dict) else None

    async def home(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await _sh.home(pool, uid))
        except Exception as exc:
            log.exception("sales home owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать сводку продаж.")

    async def team(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        members = await _st.list_members(pool, uid)
        return _json_resp({
            "members": [{"user_id": int(m["user_id"]), "role": m["role"],
                         "role_label": _st.ROLES.get(m["role"], m["role"]),
                         "name": m.get("name") or "", "on_shift": bool(m["on_shift"])}
                        for m in members],
            "roles": [{"key": k, "label": v} for k, v in _st.ROLES.items()]})

    async def team_invite(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        role = str((d or {}).get("role") or "")
        if role not in _st.ROLES:
            return _err("Выберите роль: администратор, менеджер или оператор", 400)
        bot_username = await _resolve_bot_username()
        if not bot_username:
            return _err("Ссылка сейчас не создаётся: попробуйте через минуту", 503)
        try:
            code = await _st.create_invite(pool, uid, uid, role)
        except _st.TeamError as e:
            return _err(str(e), 403)
        return _json_resp({"link": _st.invite_link(bot_username, code),
                           "role_label": _st.ROLES[role]})

    async def team_remove(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            member = int(request.match_info["member"])
        except ValueError:
            return _err("Неверный запрос", 400)
        try:
            ok = await _st.remove_member(pool, uid, uid, member)
        except _st.TeamError as e:
            return _err(str(e), 403)
        if not ok:
            return _err("Такого человека в команде нет: обновите список", 404)
        return _json_resp({"ok": True})

    async def knowledge(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        items = await _cur.pending(pool, uid, limit=KB_PAGE)
        for it in items:
            it["source_label"] = _cur.SOURCE_LABEL.get(it.get("source"), "")
        return _json_resp({"items": items, "counts": await _cur.counts(pool, uid)})

    async def knowledge_decide(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        try:
            cid = int(request.match_info["cid"])
        except ValueError:
            return _err("Неверный запрос", 400)
        action = (d or {}).get("action")
        if action == "reject":
            ok = await _cur.reject(pool, uid, cid, uid)
        elif action == "approve":
            answer = d.get("answer")
            try:
                ok = await _cur.approve(pool, uid, cid, uid,
                                        str(answer) if answer is not None else None)
            except ValueError as e:
                return _err(str(e), 400)
        else:
            return _err("Действие: одобрить или отклонить", 400)
        if not ok:
            return _err("Этот вопрос уже разобран: обновите список", 404)
        return _json_resp({"ok": True, "counts": await _cur.counts(pool, uid)})

    async def market(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await _mk.market(pool, uid))
        except Exception as exc:
            log.exception("sales market owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать спрос по городу.")

    async def market_set(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        if d is None:
            return _err("Неверный запрос: обновите экран и попробуйте снова", 400)
        try:
            return _json_resp(await _mk.set_share(pool, uid, bool(d.get("on")),
                                                  str(d.get("city") or "")))
        except ValueError as e:
            return _err(str(e), 400)

    async def shops(request):
        """Магазины владельца: ссылка, состояние канала, товары и заказы.

        Магазин (`/shop` в боте) до сих пор жил ТОЛЬКО в боте: главный экран
        продаж знал о нём одно булево поле `shop` у продавца и не показывал ни
        ссылки, ни состояния. Владелец, который ведёт продажи в мини-аппе, не
        мог ни открыть свою витрину, ни узнать, почему она пишет покупателю
        «канал не подтверждён».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_shop as _shop
        try:
            rows = await _shop.of_owner(pool, uid)
        except Exception as exc:
            log.exception("sales shops owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать магазины.")
        return _json_resp({"shops": [{
            "persona_id": int(r["persona_id"]),
            "title": r.get("title") or "Магазин",
            "channel": r.get("channel") or "",
            "channel_ok": bool(r.get("channel_ok")),
            "link": _shop.link(r["token"]),
            "goods": int(r.get("goods") or 0),
            "orders": int(r.get("orders") or 0),
            "opens": int(r.get("opens") or 0),
        } for r in rows]})

    async def shop_recheck(request):
        """Прочитать канал магазина сейчас, не дожидаясь обхода.

        Подтверждение канала и подхват новых товаров случались только в обходе
        раз в несколько часов: владелец ставил ссылку в канал и всё это время
        видел предупреждение. Правило проверки — то же самое
        (`sales_shop.recheck`), владелец лишь выбирает время.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            persona_id = int(request.match_info["persona_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор магазина", 400)
        from services import sales_shop as _shop
        from services import sales_source as _src
        shop = await _shop.of_persona(pool, persona_id)
        if not shop or int(shop.get("owner_id") or 0) != int(uid):
            return _err("Магазин не найден", 404)
        try:
            done = await _shop.recheck(pool, shop)
        except _src.SourceError as exc:
            # Причина от самого Telegram («канал закрыт», «нет постов») — это
            # не сбой сервера: владелец должен прочитать её словами.
            return _err(str(exc) or "Канал не прочитался", 409)
        except Exception as exc:
            log.exception("sales shop recheck owner=%s persona=%s", uid, persona_id)
            return _owner_reason.response(
                exc, fallback="Канал не прочитался, попробуйте позже.")
        return _json_resp({
            "ok": True,
            "channel_ok": bool(done.get("channel_ok")),
            "verified": bool(done.get("verified")),
            # Ключи — те же, что считает сам обход (`plan_sync`): добавлено,
            # цена поправлена, снято с продажи, возвращено в продажу.
            "added": int(done.get("add") or 0),
            "repriced": int(done.get("price") or 0),
            "hidden": int(done.get("hide") or 0),
            "shown": int(done.get("show") or 0),
        })

    async def shift(request):
        """Нагрузка смены (изобретение №24) — только чтение, ничего не меняет.

        Управляющий видел смену одним экраном лишь в команде бота `/shift`: в
        мини-аппе раздел «Команда» показывал состав и кто на смене, но не то,
        сколько диалогов каждый тянет и как долго работает без перерыва.
        Считает `services/shift_load`: второго счёта нагрузки нет.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import shift_load as _sl
        try:
            rows = await _sl.rows(pool, uid)
            names = await _sl.names_of(pool, uid, [r["user_id"] for r in rows])
            heavy = set(_sl.overloaded(rows))
        except Exception as exc:
            log.exception("sales shift owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать нагрузку смены.")
        return _json_resp({
            "window_hours": int(_sl.WINDOW_H),
            "break_minutes": int(_sl.BREAK_MIN),
            "people": [{
                "user_id": int(r["user_id"]),
                "name": names.get(r["user_id"]) or str(r["user_id"]),
                "dialogs": int(r["dialogs"]),
                "hard": int(r["hard"]),
                "stretch_min": int(r["stretch_min"]),
                # «Разгрузить» — только при настоящем перекосе: вдвое больше,
                # чем в среднем у ОСТАЛЬНЫХ. Иначе подсказки нет вовсе.
                "overloaded": int(r["user_id"]) in heavy,
            } for r in rows],
        })

    app.router.add_get("/api/miniapp/sales/market", market)
    app.router.add_post("/api/miniapp/sales/market", market_set)
    app.router.add_get("/api/miniapp/sales/home", home)
    app.router.add_get("/api/miniapp/sales/shops", shops)
    async def leaks(request):
        """Чужие контакты в ответах (изобретение №32). Только чтение.

        Сводка жила ТОЛЬКО в команде бота `/leaks`: владелец, который ведёт
        продажи в мини-аппе, не видел её вовсе. Сторож ничего не блокирует и
        здесь: сообщения клиентам уходили как обычно, а сотрудники о правиле
        предупреждены заранее — это повод спросить человека, а не
        доказательство увода.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import leak_guard as _lg
        try:
            rows = await _lg.digest(pool, uid)
            names = await _lg.names_of(pool, uid)
        except Exception as exc:
            log.exception("sales leaks owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать сводку по чужим контактам.")
        out = []
        for r in rows:
            at = r.get("at")
            out.append({
                "actor": int(r.get("actor") or 0),
                "name": names.get(int(r.get("actor") or 0))
                        or f"id {int(r.get('actor') or 0)}",
                # Весь номер клиента владельцу не нужен: в сводке — хвост.
                "client": str(r.get("client") or "")[-6:],
                "found": [str(f.get("value") or "")[:60]
                          for f in (r.get("found") or [])[:3]],
                "pushy": bool(r.get("pushy")),
                "at": at.isoformat() if at else "",
            })
        return _json_resp({
            "days": int(_lg.DAYS),
            "rows": out,
            "note": ("Это повод спросить человека, а не доказательство увода: "
                     "личный номер в ответе бывает и обычной работой — курьер, "
                     "мастер, второй менеджер. Ничего не блокировалось, и "
                     "сотрудники о правиле предупреждены."),
        })

    app.router.add_get("/api/miniapp/sales/shift", shift)
    async def shift_plan(request):
        """Смена по прогнозу (изобретение №34). Только чтение, ничего не ставит.

        РАЗРЫВ. Расписание считалось только для команды бота `/plan`. В
        мини-аппе, где владелец и зовёт людей в команду, его не было вовсе —
        смены ставили «как привыкли», и в чужие часы сидели лишние люди, а в
        свои не было никого.

        Честность та же, что в боте, и она здесь важнее красоты экрана:
        прогноз назван прогнозом, предел человека ИЗМЕРЕН (норм из воздуха
        нет), нехватка людей сказана прямо, а не спрятана делением поровну, и
        расписание ничего не назначает само.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import shift_plan as _sp
        try:
            data = await _sp.report(pool, uid)
        except Exception as exc:
            log.exception("sales shift_plan owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось посчитать смену по прогнозу.")
        rows = data.get("rows") or []
        capacity = data.get("capacity")
        days: list[dict] = []
        for run in _sp.runs(rows):
            dow = int(run["dow"])
            if not days or days[-1]["dow"] != dow:
                days.append({"dow": dow, "name": _sp.DOW[dow], "spans": []})
            days[-1]["spans"].append({
                "span": _sp.span_text(run),
                "need": int(run["need"]),
                "short": int(run["short"]),
            })
        short_hours = len([r for r in rows if r.get("short")])
        return _json_resp({
            "weeks": int(_sp.WEEKS),
            "team": int(data.get("team") or 0),
            # Предел измерен, а не назначен: нечего измерять — расписания нет.
            "capacity": (round(float(capacity), 1) if capacity else None),
            "days": days,
            "short_hours": short_hours,
            "reason": ("" if days else (
                "Пока не из чего считать: ни один диалог не был закреплён за "
                "человеком, и сколько диалогов ваш человек вытягивает за час, "
                "я не знаю. Норму из воздуха не возьму."
                if capacity is None else
                "За прошлые недели клиентов было слишком мало, чтобы ставить "
                "смены по часам.")),
            "note": ("Это прогноз по прошлым неделям, а не обещание: праздник, "
                     "реклама или вирусный пост его ломают. Расписание ничего "
                     "не назначает само — ставить смены вам."),
        })

    app.router.add_get("/api/miniapp/sales/leaks", leaks)
    async def quality(request):
        """Журнал Контролёра качества. Только чтение.

        РАЗРЫВ. Таблицу выводов `bot_sales_qc_findings` до сих пор не читал
        НИКТО: Контролёр складывал туда разбор каждого диалога, слал одно
        утреннее сообщение — и на этом история заканчивалась. Открыл мини-апп
        днём или на другой неделе — и узнать, что именно теряло продажи,
        негде.

        Разбор не повторяется: сюда приходят уже записанные выводы. Судьба
        исправления берётся у Куратора — «ждёт одобрения» не выдаётся за
        «исправлено».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_qc as _qc
        try:
            rows = await _qc.recent(pool, uid)
        except Exception as exc:
            log.exception("sales quality owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать журнал контролёра.")
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["kind"]] = counts.get(r["kind"], 0) + 1
        return _json_resp({
            "rows": [{
                "label": r["label"],
                "reason": r["reason"],
                # Весь номер клиента владельцу тут не нужен: хвост.
                "client": str(r["chat_id"])[-6:],
                "at": r["at"].isoformat() if r.get("at") else "",
                "fix": _qc.fix_label(r["fix"]),
            } for r in rows],
            "counts": [{"label": _qc.KIND_LABEL[k], "n": counts[k]}
                       for k in _qc.KINDS if counts.get(k)],
        })

    async def demand(request):
        """Спрос сети, который никто не закрыл. Только чтение.

        РАЗРЫВ. Эти слова сеть слышала каждый день, а показывала одной суточной
        сводкой в бот и ТОЛЬКО продавцам первых трёх недель. Владельцу на
        четвёртой неделе — нигде. Это прямой ответ на «что закупить».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import demand_map as _dm
        try:
            days = max(1, min(90, int(request.query.get("days") or _dm.WINDOW_DAYS)))
        except (TypeError, ValueError):
            days = _dm.WINDOW_DAYS
        try:
            data = await _dm.for_owner(pool, uid, days=days)
        except Exception as exc:
            log.exception("sales demand owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать спрос сети.")
        return _json_resp(data)

    async def secret_rounds(request):
        """Мои тайные круги («тихо», «если», «тайно»). Только чтение.

        РАЗРЫВ. Круги запускаются строкой «@бот тихо …» в ЧУЖОМ чате. Автор
        уходит из того чата — и больше нигде не видит ни сколько человек
        ответило, ни чем всё кончилось. В мини-аппе этого не было вовсе.

        ЧТО ТУТ НЕ ПОКАЗЫВАЕТСЯ И НЕ БУДЕТ: чей-либо ответ. Ответы стёрты при
        подведении итога, а совпадение в «тайном» знают только двое — автор
        круга тоже видит лишь то, что видит чат.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_secret as _ss
        try:
            rows = await _ss.mine(pool, uid)
        except Exception as exc:
            log.exception("sales secret rounds owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать ваши круги.")
        try:
            bot_username = await _resolve_bot_username()
        except Exception:
            # Имя бота — только для подсказки; без него экран всё равно нужен.
            bot_username = ""
        return _json_resp({
            "rows": rows,
            "bot": bot_username,
            "min_people": _ss.MIN_PEOPLE,
            "note": ("Видно только то, что видит сам чат: сколько ответило и"
                     " чем кончилось. Чей-либо ответ не показывается никогда."),
        })

    async def voice(request):
        """Расшифровка голосовых клиентов: включено или нет (изобретение №21).

        РАЗРЫВ. Выключатель жил ОДНОЙ кнопкой в меню продавца в боте
        (/voice). Пока он выключен, ничего не распознаётся и ни один черновик
        не приходит — а узнать в мини-аппе, включено ли это у вас, было
        негде.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import voice_to_work as _vw
        try:
            if request.method == "POST":
                body = await _body(request) or {}
                on = body.get("on")
                if not isinstance(on, bool):
                    return _err("Укажите, включать или выключать", 400)
                await _vw.set_enabled(pool, uid, on)
                # Перечитываем: «сохранил» без перечитывания — обещание.
                if await _vw.enabled(pool, uid) is not on:
                    return _err("Настройка не сохранилась — попробуйте ещё раз",
                                503)
            enabled = await _vw.enabled(pool, uid)
        except Exception as exc:
            log.exception("sales voice owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать настройку голосовых.")
        return _json_resp({
            "enabled": enabled,
            "note": ("Голосовое клиента станет расшифровкой, одной строкой сути"
                     " и черновиком ответа на пульте продаж. Сам файл никуда не"
                     " денется: расшифровка может ошибиться."),
            "cost": ("Распознавание идёт в счёт вашего тарифа. Сбой — прежний"
                     " путь: человек получит файл, как и раньше."),
        })

    app.router.add_get("/api/miniapp/sales/shift_plan", shift_plan)
    app.router.add_get("/api/miniapp/sales/voice", voice)
    app.router.add_post("/api/miniapp/sales/voice", voice)
    app.router.add_get("/api/miniapp/sales/secret", secret_rounds)
    app.router.add_get("/api/miniapp/sales/demand", demand)
    app.router.add_get("/api/miniapp/sales/quality", quality)
    app.router.add_post("/api/miniapp/sales/shop/{persona_id}/recheck", shop_recheck)
    app.router.add_get("/api/miniapp/sales/team", team)
    app.router.add_post("/api/miniapp/sales/team/invite", team_invite)
    app.router.add_delete("/api/miniapp/sales/team/{member}", team_remove)
    app.router.add_get("/api/miniapp/sales/knowledge", knowledge)
    app.router.add_post("/api/miniapp/sales/knowledge/{cid}", knowledge_decide)
