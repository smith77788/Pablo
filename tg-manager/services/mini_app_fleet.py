"""Флот — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: маршруты `/api/miniapp/fleet*` —
диагностика «почему флот не исполняет», разбор отсеявшихся на шаге воронки
аккаунтов, единое обслуживание флота, состояние губернатора темпа, мягкие
предупреждения перед массовой операцией и пульс парка (состояние каждого
аккаунта с причиной человеку).

Семейство выбрано для выноса как связное: все пять ручек читают состояние
ФЛОТА и делегируют работу сервисам (`fleet_doctor`, `fleet_maintenance`,
`fleet_governor`, `infra_orchestrator`), своей бизнес-логики не держат и с
остальным монолитом делят только общие помощники ответа.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно. `fleet_warnings` лежала в монолите в тысяче
строк от остальных четырёх — здесь она рядом с ними, и это единственное, что
изменилось в её окружении.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты флота на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _page_meta, log,
    )
    from services.security import validate_string

    async def fleet_registry(request: web.Request) -> web.Response:
        """Реестр прямых подключений. Статусы отражают только записи Infragram."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import fleet_registry as registry

        kind = request.query.get("kind", "all")
        attention = request.query.get("attention", "0")
        role = request.query.get("role", "all")
        try:
            offset = int(request.query.get("offset", "0"))
        except ValueError:
            return _err("Неверный номер страницы", 400)
        if not 0 <= offset <= 1_000_000:
            return _err("Неверный номер страницы", 400)
        if kind not in registry.KINDS or role not in registry.ROLES or attention not in ("0", "1"):
            return _err("Неизвестный фильтр реестра", 400)
        query = (request.query.get("q") or "").strip()[:120].removeprefix("@")
        try:
            data = await registry.read_registry(pool, uid, query, kind, attention == "1", offset, role)
        except Exception:
            log.exception("fleet_registry uid=%s", uid)
            response = _err("Реестр временно недоступен. Повторите запрос.", 503)
            response.headers["Cache-Control"] = "no-store"
            return response
        response = _json_resp(data)
        response.headers["Cache-Control"] = "no-store"
        return response

    def fleet_snapshot_unavailable() -> web.Response:
        response = _err("Не удалось проверить состояние флота. Повторите запрос.", 503)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def fleet_diagnose(request: web.Request) -> web.Response:
        """Диагностика «почему флот не исполняет»: воронка отбора аккаунтов +
        конфиг + залипшие операции + последние реальные ошибки."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import fleet_doctor
        try:
            return _json_resp(await fleet_doctor.diagnose(pool, uid))
        except fleet_doctor.FleetSnapshotUnavailable:
            return fleet_snapshot_unavailable()
        except Exception as exc:
            log.exception("fleet_diagnose uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось поставить диагноз флоту.")

    async def fleet_diagnose_blocked(request: web.Request) -> web.Response:
        """Какие именно аккаунты отсеялись на шаге воронки — и чем они больны.

        Вердикт «Ни у одного аккаунта нет сессии» называет болезнь, но не
        больных: выяснить, какие это аккаунты, экран не позволял, и чинить
        приходилось наугад по всему флоту.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import fleet_doctor
        step = validate_string(request.query.get("step"), 32, required=False) or ""
        if step not in fleet_doctor.FUNNEL_STEPS:
            return _err("Неизвестный шаг воронки", 400)
        limit = _list_limit(request, 100, 300)
        try:
            rows = await pool.fetch(
                "SELECT id, phone, first_name, username, is_active, "
                f"{fleet_doctor.HAS_SESSION_SQL} AS has_session, "
                "COALESCE(acc_status,'active') AS acc_status, "
                "(cooldown_until IS NOT NULL AND cooldown_until > NOW()) AS cd_active, "
                "trust_score "
                "FROM tg_accounts WHERE owner_id=$1 ORDER BY id",
                uid,
            )
            blocked = fleet_doctor.step_blockers(fleet_doctor.snapshot_with_local_cooldown(rows), step)
        except Exception as exc:
            log.warning("fleet_diagnose_blocked snapshot unavailable owner=%s (%s)",
                        uid, type(exc).__name__)
            return fleet_snapshot_unavailable()
        items = [{
            "id": b.get("id"),
            "label": (b.get("first_name") or (("@" + b["username"]) if b.get("username") else None)
                      or b.get("phone") or f"Аккаунт {b.get('id')}"),
            "reason": b.get("reason", ""),
        } for b in blocked[:limit]]
        return _json_resp({"step": step, "items": items, "total": len(blocked)})

    async def fleet_sweep(request: web.Request) -> web.Response:
        """Единое обслуживание флота «сделать всё разом»: параллельно по ботам,
        аккаунтам и каналам — проверить живость и (по желанию) удалить мёртвое.

        body: {delete: bool, preview: bool}. delete=false — только проверка;
        delete=true,preview=true — посчитать, что удалится (без удаления);
        delete=true,preview=false — удалить мёртвое. Удаляется только то, что
        ТОЧНО мёртвое (бот с отозванным токеном, аккаунт с терминальным
        статусом); «не ответившие» не трогаются.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        want_delete = bool(body.get("delete"))
        preview = bool(body.get("preview"))
        try:
            from services import fleet_maintenance
            return _json_resp(await fleet_maintenance.sweep_fleet(
                pool, uid, delete=want_delete, preview=preview))
        except Exception as exc:
            log.exception("fleet_sweep uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Чистка флота не выполнена.")

    async def fleet_governor_status(request: web.Request) -> web.Response:
        """Состояние глобального губернатора темпа: уровень, множитель, причина."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import fleet_governor
            return _json_resp(await fleet_governor.status(pool, uid))
        except Exception as exc:
            log.exception("fleet_governor_status uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать режим бережной работы.")

    async def fleet_warnings(request: web.Request) -> web.Response:
        """Мягкие предупреждения перед массовой операцией.

        Оба предупреждения давно существуют, но показывались ТОЛЬКО в боте:
        основной интерфейс — мини-апп — запускал массовые операции вслепую.
        Fail-open: предупреждения не должны мешать работать.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        warnings = []
        try:
            from services import infra_orchestrator as _io
            for fn in (_io.get_pressure_warning, _io.get_readiness_warning,
                       _io.get_dead_proxy_warning):
                try:
                    w = await fn(pool, uid)
                except Exception:
                    w = None
                if w:
                    warnings.append(w)
        except Exception:
            log.debug("fleet_warnings uid=%s", uid, exc_info=True)
        return _json_resp({"warnings": warnings})

    async def fleet_pulse(request: web.Request) -> web.Response:
        """Пульс парка: состояние КАЖДОГО аккаунта и причина человеку.

        Ответ на вопрос владельца «из 52 аккаунтов работают 20, а почему
        непонятно». Бот отвечал на него с ноября (`bot/handlers/fleet_pulse.py`),
        мини-апп — нет: экран «Аккаунты» показывал статус из таблицы, а
        статусом дело не исчерпывается. Аккаунт без сессии, с мёртвым прокси,
        исчерпавшим дневной лимит или с низким доверием в таблице выглядит
        «активным», но инвайт и рассылка его не возьмут — и операция честно
        обрабатывает ноль целей.

        Причины считает `fleet_pulse.account_states` по тем же полям, что
        читает дверь выбора аккаунтов, поэтому экран не может сказать «готов»
        про того, кого не берут.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import fleet_pulse as _fp
            states = await _fp.account_states(pool, uid)
            summary = _fp.summarize(states)
            limit = _list_limit(request, 50, 300)
            offset = _list_offset(request)
            # Сколько аккаунтов рабочие, но часть операций их не возьмёт:
            # «готов» с подсказкой — это не то же, что «готов».
            limited = sum(1 for a in states if a.get("hint"))
            # problems=1 — только те, кому есть что объяснить: не готовые и
            # готовые с оговоркой. Экран «Аккаунты» показывал пульсом ВСЕ
            # аккаунты карточками, а ниже — тот же парк своим списком: владелец
            # видел каждый аккаунт дважды подряд (жалоба 01.12.2026). Сводка
            # при этом считается по всему парку.
            listed = states
            if (request.query.get("problems") or "") in ("1", "true"):
                listed = [a for a in states
                          if a.get("state") != "ready" or a.get("hint")]
            total = len(listed)
            page = listed[offset:offset + limit]
            # Остаток дневного бюджета действий. Пульс говорил «дневной лимит
            # исчерпан», но не говорил, СКОЛЬКО осталось у остальных: человек
            # не мог понять, хватит ли флота на задуманную операцию, пока она
            # не останавливалась на середине. Считаем только по показанной
            # странице — это запрос к operation_audit, и по всему парку он
            # стоил бы заметно дороже ради цифры, которой на экране не видно.
            budget_limit = 0
            try:
                from services import account_budget as _ab
                budget_limit = await _ab.get_daily_budget(pool)
                left = await _ab.remaining_bulk(
                    pool, [a["id"] for a in page], limit=budget_limit)
                for a in page:
                    a["budget_left"] = left.get(a["id"])
                    a["budget_limit"] = budget_limit or None
            except Exception:
                # Fail-soft: остаток — украшение пульса, а не его суть. Но
                # молча подставлять ноль нельзя: ноль здесь значит «больше
                # ничего нельзя», а это другое утверждение. Собственный сбой
                # счёта движок уже закрывает сам — `remaining_bulk` на
                # нечитаемом счёте отдаёт НОЛЬ, ровно как отбор перед
                # операцией, то есть ноль на экране совпадает с тем, что
                # исполнитель и сделает. Здесь ловится только отказ уровнем
                # выше (нет модуля, нет колонки) — там остатка не существует.
                log.debug("fleet_pulse: остаток бюджета uid=%s", uid, exc_info=True)
                for a in page:
                    a.setdefault("budget_left", None)
                    a.setdefault("budget_limit", None)
            return _json_resp({
                "items": page,
                "budget_limit": budget_limit or None,
                "summary": summary,
                "limited": limited,
                "page": _page_meta(offset, limit, len(page), total),
            })
        except Exception as exc:
            log.exception("fleet_pulse uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать пульс парка.")

    async def fleet_safety(request: web.Request) -> web.Response:
        """Настройки защиты от банов: прочитать (GET) или сохранить (POST).

        POST принимает {careful: bool, careful_strength?: soft|normal|strong,
        daily_dm_cap?: int}. strength и cap необязательны — прежний вызов с
        одним флагом careful работает как раньше.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import fleet_governor
        if request.method == "POST":
            try:
                body = await request.json()
            except Exception:
                return _err("Неверное тело запроса", 400)
            if not isinstance(body, dict) or not isinstance(body.get("careful"), bool):
                return _err("Укажите, включить ли бережный режим", 400)
            strength = body.get("careful_strength")
            if strength is not None and strength not in fleet_governor.CAREFUL_STRENGTH:
                return _err("Сила бережного режима — мягкая, обычная или сильная", 400)
            cap = body.get("daily_dm_cap")
            if cap is not None:
                try:
                    cap = int(cap)
                except (TypeError, ValueError):
                    return _err("Суточный лимит ЛС — целое число", 400)
                if cap < 0 or cap > fleet_governor.DAILY_DM_CAP_MAX:
                    return _err(
                        f"Суточный лимит ЛС — от 0 до {fleet_governor.DAILY_DM_CAP_MAX} "
                        "(0 — без потолка)", 400)
            radar = body.get("radar")
            if radar is not None and not isinstance(radar, bool):
                return _err("Радар жалоб — включён или выключен", 400)
            warm = body.get("warm_paths")
            if warm is not None and not isinstance(warm, bool):
                return _err("Тёплые пути — включены или выключены", 400)
            camo = body.get("camouflage")
            if camo is not None and not isinstance(camo, bool):
                return _err("Маскировка — включена или выключена", 400)
            try:
                await fleet_governor.set_careful_mode(
                    pool, uid, body["careful"], strength=strength, daily_dm_cap=cap,
                    radar=radar, warm_paths=warm, camouflage=camo)
            except Exception as exc:
                log.exception("fleet_safety set uid=%s", uid)
                return _owner_reason.response(
                    exc, fallback="Режим бережной работы не сохранён.")
        out = await fleet_governor.safety_settings(pool, uid)
        out["multiplier"] = out.get("careful_mult", fleet_governor.CAREFUL_MULT)
        out["daily_dm_cap_max"] = fleet_governor.DAILY_DM_CAP_MAX
        return _json_resp(out)

    app.router.add_get("/api/miniapp/fleet/registry", fleet_registry)
    app.router.add_get("/api/miniapp/fleet/governor", fleet_governor_status)
    app.router.add_get("/api/miniapp/fleet/safety", fleet_safety)
    app.router.add_post("/api/miniapp/fleet/safety", fleet_safety)
    app.router.add_get("/api/miniapp/fleet/diagnose", fleet_diagnose)
    app.router.add_get("/api/miniapp/fleet/diagnose/blocked", fleet_diagnose_blocked)
    app.router.add_post("/api/miniapp/fleet/sweep", fleet_sweep)
    app.router.add_get("/api/miniapp/fleet/warnings", fleet_warnings)
    app.router.add_get("/api/miniapp/fleet/pulse", fleet_pulse)
