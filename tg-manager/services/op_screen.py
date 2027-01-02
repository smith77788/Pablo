"""Экран операции: то, что экран ДОБАВЛЯЕТ к статусу, — чистые функции без БД.

Статус, честные счётчики целей (`op_status.target_breakdown`), исполнители и
журнал уже отдаёт `GET /api/miniapp/operation/{id}`. По ТЗ владельца экрану
операции не хватало ещё шести вещей, и все они считаются из того же ответа:

* `header`    — кто и откуда запустил, проект;
* `admission` — «выбрано / допущено / реально участвовало» словами;
* `stop_confirm` — подтверждение «Остановить» с ТОЧНЫМИ целями и последствиями;
* `history`   — события по времени (кто запустил, когда отложила система,
                когда пришёл результат, кто остановил);
* `guard`     — РАЗДЕЛЬНО «Факты системы» и «Рекомендация»;
* `outcome`   — «Что получилось?» у завершённой операции;
* `params_policy` — что из параметров можно изменить и когда.

Решения здесь, а не в шаблонной строке экрана: их можно проверить без базы
и часов (время «сейчас» — аргумент), tests/test_op_screen_model.py.

Рекомендация собирается ПРАВИЛАМИ по фактам. Она предлагает только три вещи —
приостановить, проверить причины, снизить нагрузку — и никогда не отменяет
запрет системы, не расширяет аудиторию, не переносит работу на другие
аккаунты и не обещает отсутствия блокировок.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from services import account_status  # словарь статусов: без зависимостей

LIVE = ("running", "pausing", "waiting", "paused", "stopping", "needs_review")
TERMINAL = ("done", "partial", "failed", "stopped")
# Какие статусы считаем негодными для работы и как они читаются владельцу —
# и то, и другое из единственного словаря (services/account_status.py). Свой
# набор слов здесь говорил «заблокирован», «удалён», «сессия истекла» вместо
# «забанен», «аккаунт удалён», «сессия отозвана»: один и тот же аккаунт
# читался по-разному на соседних экранах. А свой НАБОР статусов означал бы,
# что седьмой статус словаря тихо станет рабочим.
_BAD_ACC = {code: account_status.ru_label(code)
            for code in sorted(account_status.DEAD_STATUSES)}


def _int(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _dt(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, str) and v:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def _iso(v: Any) -> str | None:
    d = _dt(v)
    return d.isoformat() if d else None


def _states(d: dict) -> dict[str, int]:
    t = d.get("targets") if isinstance(d.get("targets"), dict) else None
    out: dict[str, int] = {}
    for s in (t or {}).get("states") or []:
        if isinstance(s, dict) and s.get("key"):
            out[str(s["key"])] = out.get(str(s["key"]), 0) + _int(s.get("n"))
    return out


def _total(d: dict) -> int:
    t = d.get("targets") if isinstance(d.get("targets"), dict) else None
    return _int((t or {}).get("total")) if t else _int(d.get("total_items"))


def _is_flood(text: str) -> bool:
    t = (text or "").lower()
    return any(w in t for w in ("flood", "флуд", "лимит telegram", "пауза telegram",
                                "ограничил", "slowmode"))


# ── Шапка ────────────────────────────────────────────────────────────────────

def header(d: dict, params: dict) -> dict:
    src = "ручной запуск"
    if params.get("template_id") or d.get("template_id"):
        src = "шаблон"
    elif params.get("scenario_id") or params.get("workflow_id") or params.get("run_id"):
        src = "сценарий автоматизации"
    elif params.get("retry_of") or params.get("source_op_id"):
        src = "повтор операции №" + str(_int(params.get("retry_of") or params.get("source_op_id")))
    elif params.get("scheduled") or params.get("schedule_id"):
        src = "расписание"
    return {"creator": "Вы", "source": src, "platform": "Telegram"}


# ── Исполнители: выбрано / допущено / реально участвовало ────────────────────

def admission(d: dict) -> dict | None:
    ex = [e for e in (d.get("executors") or []) if isinstance(e, dict)]
    if not ex:
        return None
    chosen = [e for e in ex if e.get("chosen")]
    selected = len(chosen) or len(ex)
    pool = chosen or ex
    admitted = sum(1 for e in pool if not e.get("stopped")
                   and str(e.get("acc_status") or "").lower() not in _BAD_ACC)
    has_outcome = any(isinstance(e.get("outcome"), dict) for e in ex)
    took = sum(1 for e in ex if isinstance(e.get("outcome"), dict)
               and (_int(e["outcome"].get("ok")) + _int(e["outcome"].get("err"))) > 0)
    text = f"Выбрано {selected}, допущено {admitted}"
    text += (". Срок хранения журнала участия истёк." if d.get("journal_pruned")
             else f", реально участвовало {took}." if has_outcome
             else ". Кто реально участвовал, эта операция в журнал не пишет.")
    return {"selected": selected, "admitted": admitted,
            "participated": took if has_outcome and not d.get("journal_pruned") else None, "text": text}


# ── Подтверждение остановки ──────────────────────────────────────────────────

def stop_confirm(d: dict) -> dict | None:
    lc = str(d.get("lifecycle") or "")
    if lc not in ("running", "pausing", "waiting", "paused", "needs_review"):
        return None
    s, total = _states(d), _total(d)
    done = s.get("done", 0)
    left = sum(s.get(k, 0) for k in ("waiting", "running", "deferred", "untouched", "unlogged"))
    if not s:
        left = max(0, total - _int(d.get("done_items")))
    started = lc in ("running", "pausing")
    title = "Остановить операцию?" if started else "Отменить операцию?"
    targets = (f"Из {total} целей выполнено {done}. Не будут выполнены: {left}."
               if total else "Объём операции не известен — остановятся все оставшиеся действия.")
    cons = ("Уже сделанное останется сделанным и не откатится. "
            + ("Текущее действие доиграет: до подтверждения исполнителя статус будет "
               "«Остановка запрошена», и только потом — «Остановлена». "
               if started else "")
            + "Вернуть операцию нельзя — только повторить заново.")
    return {"title": title, "targets": targets, "consequences": cons,
            "button": "Остановить" if started else "Отменить"}


# ── История ──────────────────────────────────────────────────────────────────

def _until(at: datetime, zone) -> str:
    """Время отсрочки в поясе владельца (services/owner_time); без пояса — UTC с пометкой."""
    if zone is None:
        return at.strftime("%d.%m %H:%M") + " UTC"
    from services.owner_time import fmt_local
    return fmt_local(at, zone, year=False)


def history(d: dict, now: datetime, zone=None) -> list[dict]:
    ev: list[dict] = []

    def add(at, kind, text, actor=None, target=None):
        a = _iso(at)
        if a:
            ev.append({"at": a, "kind": kind, "text": text[:200],
                       "actor": actor, "target": target})

    lc = str(d.get("lifecycle") or "")
    add(d.get("created_at"), "created", "Операция создана", "вы")
    sch = _dt(d.get("scheduled_for"))
    if sch and sch > now and lc == "waiting":
        reason = str(d.get("error_msg") or "")
        add(d.get("created_at"), "deferred",
            ("Система отложила действие: пауза Telegram" if _is_flood(reason)
             else "Запуск запланирован") + f" до {_until(sch, zone)}",
            "система")
    add(d.get("started_at"), "started", "Исполнитель взял операцию в работу", "система")
    for f in (d.get("accounts_impact") or [])[:10]:
        if isinstance(f, dict) and _int(f.get("floods")):
            name = (f.get("first_name") or f.get("phone") or f"#{f.get('id')}")
            add(d.get("started_at") or d.get("created_at"), "flood",
                f"Telegram ставил паузу аккаунту {name}: {_int(f['floods'])} раз"
                + (f", до {_int(f.get('max_wait'))} с" if f.get("max_wait") else ""),
                "Telegram")
    le = d.get("last_event") if isinstance(d.get("last_event"), dict) else None
    if le and le.get("age_s") is not None:
        from datetime import timedelta
        at = now - timedelta(seconds=_int(le.get("age_s")))
        add(at, "last_result", "Последняя запись журнала", "исполнитель",
            target=str(le.get("target") or "")[:120] or None)
    stopped = d.get("stopped_account_ids") or []
    if stopped:
        add(d.get("started_at") or d.get("created_at"), "accounts_stopped",
            f"Сняты с операции аккаунты: {len(stopped)}", "вы")
    if lc == "pausing":
        add(now, "pause_requested", "Запрошена пауза — ждём завершения текущего действия", "вы")
    if lc in ("stopping", "stopped"):
        add(d.get("finished_at") or now, "stop_requested", "Запрошена остановка", "вы")
    fin = {"stopped": "Исполнитель подтвердил остановку", "done": "Операция завершена",
           "partial": "Завершена с частичным результатом",
           "failed": "Завершена без результата"}.get(lc)
    if fin and lc != "stopped":
        add(d.get("finished_at"), "finished", fin, "система")
    elif lc == "stopped":
        add(d.get("finished_at"), "finished", fin, "исполнитель")
    ev.sort(key=lambda e: e["at"])
    return ev


# ── Факты системы и рекомендация ─────────────────────────────────────────────

def guard(d: dict, now: datetime) -> dict:
    lc = str(d.get("lifecycle") or "")
    ex = [e for e in (d.get("executors") or []) if isinstance(e, dict)]
    facts: list[dict] = []
    live = lc in LIVE
    wait = d.get("active_wait") if isinstance(d.get("active_wait"), dict) else None
    if live and wait and _dt(wait.get("until")) and _dt(wait["until"]) > now:
        facts.append({"tone": "warn", "text": (
            "Действует ограничение Telegram" if wait.get("kind") == "telegram_limit"
            else "Действует внутренняя пауза защиты"), "until": _iso(wait["until"])})
    bad = [e for e in ex if str(e.get("acc_status") or "").lower() in _BAD_ACC]
    if bad:
        facts.append({"tone": "bad", "text": "Не допускаются к работе: " + ", ".join(
            f"{e.get('name')} ({_BAD_ACC[str(e['acc_status']).lower()]})" for e in bad[:4])
            + ("…" if len(bad) > 4 else "")})
    cool = [e for e in ex if str(e.get("acc_status") or "").lower() == "cooldown"]
    if live and cool:
        facts.append({"tone": "warn", "text": f"На паузе Telegram аккаунтов: {len(cool)}"})
    floods = sum(_int(e.get("floods")) for e in ex)
    if floods:
        facts.append({"tone": "warn" if live else "muted",
                      "text": f"Пауз Telegram за операцию: {floods}"})
    adm = admission(d)
    if adm:
        facts.append({"tone": "info", "text": adm["text"]})
    stall = _int(d.get("stall_min")) or 90
    le = d.get("last_event") if isinstance(d.get("last_event"), dict) else None
    idle_min = _int(le.get("age_s")) // 60 if le else None
    if lc == "running" and idle_min is not None and idle_min >= max(10, stall // 3):
        facts.append({"tone": "warn", "text": f"Новых записей в журнале нет {idle_min} мин"})
    facts.append({"tone": "muted", "text": "Проверено", "at": now.isoformat()})

    s, total = _states(d), _total(d)
    processed = s.get("done", 0) + s.get("failed", 0)
    rec = None
    if lc == "running" and bad:
        rec = {"action": "pause", "label": "Приостановить",
               "text": f"Во время операции ограничено аккаунтов: {len(bad)}.",
               "basis": "Ограничения посреди работы — сигнал, что темп или содержание "
                        "вызывают реакцию Telegram.",
               "consequences": "Операция встанет после текущего действия; продолжить "
                               "можно после проверки причин."}
    elif lc == "running" and floods >= 3 and not d.get("journal_unavailable"):
        rec = {"action": "reduce", "label": "Повторить с правками",
               "text": f"Telegram ставил паузы {floods} раз за эту операцию.",
               "basis": "Частые паузы значат, что темп выше, чем терпит Telegram.",
               "consequences": "Снизить темп можно только новым запуском: это новый план "
                               "и новый предпросмотр. Текущая операция не меняется."}
    elif processed >= 10 and s.get("failed", 0) * 2 > processed and lc in (
            "running", "partial", "failed", "stopped"):
        rec = {"action": "check", "label": "Проверить причины",
               "text": f"Больше половины целей с ошибкой ({s['failed']} из {processed}).",
               "basis": "Ошибки обычно повторяются по одной причине — её видно в журнале.",
               "consequences": "Ничего не меняется, пока вы не решите сами."}
    elif s.get("needs_check") and lc in TERMINAL:
        rec = {"action": "check", "label": "Открыть цели для сверки",
               "text": f"Исход {s['needs_check']} целей не подтверждён.",
               "basis": "Запрос ушёл, ответа нет. Повтор вслепую может выполнить "
                        "действие второй раз.",
               "consequences": "Сверка ничего не повторяет."}
    del total
    # Завершённой операции живые предупреждения уже не принадлежат.
    if lc in TERMINAL:
        facts = [f for f in facts if f["tone"] in ("info", "muted", "bad")]
    return {"facts": facts, "advice": rec, "advice_source": "rules"}


# ── «Что получилось?» ────────────────────────────────────────────────────────

def _farm_tend_outcome(result: object) -> list[str]:
    # A missing counter is not zero. This is a persisted aggregate from the
    # worker, not proof of individual external actions or of their absence.
    keys = ("posts", "bot_posts", "joins", "views", "chat", "checked", "post_fail", "lost")
    if not isinstance(result, dict) or any(
        type(result.get(key)) is not int or not 0 <= result[key] <= 2**63 - 1 for key in keys
    ):
        return []
    bot_checks = result.get("bot_checks", 0)  # older worker receipts have no separate counter
    if type(bot_checks) is not int or not 0 <= bot_checks <= 2**63 - 1:
        return []
    done = sum(result[key] for key in keys[:5]) + bot_checks
    lines = [f"Выполнено действий: {done}." if done else "За этот запуск не выполнено ни одного действия."]
    if bot_checks:
        lines.append(f"Проверок ботов: {bot_checks}.")
    for key, label in (("checked", "Проверено ресурсов"), ("post_fail", "Публикаций не выполнено"),
                       ("lost", "Ресурсов отмечено потерянными")):
        if result[key]:
            lines.append(f"{label}: {result[key]}.")
    selection = result.get("selection")
    if (not result["posts"] and not result["bot_posts"] and isinstance(selection, dict)
            and all(type(selection.get(k)) is int and 0 <= selection[k] <= 2**31 - 1
                    for k in ("channel_group", "bot"))):
        selected = selection["channel_group"] + selection["bot"]
        lines.append(
            f"В выборке к публикации или проверке бота: {selected}."
            if selected else "В выборку на этот запуск не попали ресурсы для публикаций или проверок ботов.")
    blockers = result.get("tend_blockers")
    if isinstance(blockers, dict):
        for key, label in (
            ("executor_unavailable", "Ресурсов без подходящего исполнителя"),
            ("lease_denied", "Ресурсов без резерва исполнителя"),
            ("notext", "Слотов без текста для публикации"),
            ("dup", "Слотов уже занято, повтор не запускался"),
            ("bot_no_token", "Ботов без токена для публикации"),
            ("check_unavailable", "Проверок живости отложено: создатель недоступен"),
            ("check_failed", "Проверок живости без ответа Telegram, повтор позже"),
        ):
            count = blockers.get(key)
            if type(count) is int and 0 < count <= 2**31 - 1:
                lines.append(f"{label}: {count}.")
    issues = result.get("tend_issues")
    if isinstance(issues, list):
        shown = 0
        for item in issues[:15]:
            if not isinstance(item, dict):
                continue
            title, reason = item.get("title"), item.get("reason")
            if not (isinstance(title, str) and isinstance(reason, str) and title and reason):
                continue
            lines.append(f"• «{title[:60]}»: {reason[:200]}.")
            shown += 1
        if shown and any(isinstance(i, dict) and "некем публиковать" in str(i.get("reason"))
                         for i in issues[:15]):
            lines.append("Такие ресурсы отложены до следующей попытки, пустые запуски "
                         "по ним не повторяются. Проверьте аккаунты во «Флоте».")

    return lines


def outcome(d: dict, *, executor_result: object = None) -> dict | None:
    lc = str(d.get("lifecycle") or "")
    if lc not in TERMINAL:
        return None
    s, total = _states(d), _total(d)
    lines = []
    if d.get("journal_pruned"):
        s = {}
    if s:
        lines.append(f"Выполнено: {s.get('done', 0)} из {total}.")
        for k, lbl in (("failed", "С ошибкой"), ("skipped", "Пропущено с причиной"),
                       ("needs_check", "Нужна сверка — исход не подтверждён"),
                       ("cancelled", "Не начаты из-за остановки"),
                       ("untouched", "Не начаты из-за остановки"),
                       ("deferred", "Отложены и не выполнены")):
            if s.get(k):
                lines.append(f"{lbl}: {s[k]}.")
    else:
        if d.get("op_type") == "farm_tend" and lc == "done":
            lines.extend(_farm_tend_outcome(executor_result))
        lines.append("Срок хранения журнала по целям истёк." if d.get("journal_pruned") else
                     "Журнал по целям временно недоступен." if d.get("journal_unavailable") else
                     "Журнала по целям нет — итог только со слов исполнителя.")
    if lc == "stopped":
        lines.append("Остановлена владельцем; исполнитель подтвердил остановку.")
    nxt = None
    if s.get("needs_check"):
        nxt = "Сначала сверьте цели с неподтверждённым исходом, потом решайте о повторе."
    elif s.get("failed") and d.get("retry_targets_ok"):
        nxt = "Можно повторить только упавшие цели — уже выполненные не повторятся."
    elif s.get("failed"):
        nxt = "Посмотрите причины ошибок в журнале перед повтором."
    return {"title": "Что получилось?", "lines": lines, "next": nxt}


# ── Сравнение с прошлым прогоном (ТЗ 05 «Replay: compare with previous run») ──

def _secs(a: Any, b: Any) -> int | None:
    x, y = _dt(a), _dt(b)
    return int((y - x).total_seconds()) if x and y and y >= x else None


def _dur(sec: int) -> str:
    if sec < 90:
        return f"{sec} с"
    if sec < 5400:
        return f"{round(sec / 60)} мин"
    return f"{sec / 3600:.1f} ч".replace(".", ",")


def compare_prev(d: dict, prev: dict | None, zone=None) -> list[str]:
    """Строки «Сравнение с прошлым прогоном» для итога операции.

    prev — прошлый завершённый прогон той же работы владельца: предок по
    повтору/копии, иначе прошлая операция того же типа и названия
    (выборка — services/mini_app_operations). Только факты из очереди:
    сделано из скольких, ошибок, длительность. Без prev — пусто.
    """
    if not isinstance(prev, dict) or not prev.get("id"):
        return []
    when = _dt(prev.get("finished_at") or prev.get("created_at"))
    head = f"Прошлый прогон — операция №{_int(prev.get('id'))}"
    if when:
        head += " от " + _until(when, zone)
    p_tot, p_done, p_err = _int(prev.get("total_items")), _int(prev.get("done_items")), _int(prev.get("err_cnt"))
    s = _states(d)
    tot = _total(d)
    done = s.get("done", 0) if s else _int(d.get("done_items"))
    err = s.get("failed", 0) if s else _int(d.get("err_cnt"))
    out = [head + f": выполнено {p_done} из {p_tot}, ошибок {p_err}."]
    diff = []
    if tot and p_tot:
        r, pr = done / tot, p_done / p_tot
        if abs(r - pr) >= 0.005:
            diff.append(f"доля выполненного {'выше' if r > pr else 'ниже'} "
                        f"на {abs(round((r - pr) * 100))} п.п.")
    if err != p_err:
        diff.append(f"ошибок {'меньше' if err < p_err else 'больше'} на {abs(err - p_err)}")
    a, b = _secs(d.get("started_at"), d.get("finished_at")), _secs(prev.get("started_at"), prev.get("finished_at"))
    if a is not None and b is not None and b > 0 and abs(a - b) >= max(60, b // 10):
        diff.append(f"шло {_dur(a)} против {_dur(b)}")
    out.append(("Сейчас: " + ", ".join(diff) + ".") if diff else "Сейчас: так же, как в прошлый раз.")
    return out


def _with_prev(out: dict | None, d: dict, prev: dict | None, zone) -> dict | None:
    if out is not None:
        out["lines"] = list(out.get("lines") or []) + compare_prev(d, prev, zone)
    return out


# ── Параметры: что и когда можно менять ──────────────────────────────────────

def params_policy(d: dict) -> str:
    lc = str(d.get("lifecycle") or "")
    if d.get("journal_unavailable") and lc in TERMINAL + ("waiting", "paused"):
        return "Журнал временно недоступен. Обновите карточку перед решением о повторе."
    if lc in TERMINAL:
        return ("Операция завершена — её параметры не меняются. «Повторить с правками» "
                "создаст новую операцию с новым предпросмотром.")
    if lc in ("waiting", "paused"):
        return ("Изменить цели или параметры можно новым запуском через «Повторить с "
                "правками»: прежний предпросмотр и подтверждение при этом аннулируются.")
    return ("Во время работы параметры не меняются, чтобы не разойтись с уже "
            "сделанным. Приостановите операцию, если нужно что-то изменить.")


def extras(d: dict, params: dict | None = None, now: datetime | None = None, *,
           executor_result: object = None, zone=None, prev: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    params = params if isinstance(params, dict) else {}
    return {
        "header": header(d, params),
        "admission": admission(d),
        "stop_confirm": stop_confirm(d),
        "history": history(d, now, zone),
        "guard": guard(d, now),
        "outcome": _with_prev(outcome(d, executor_result=executor_result), d, prev, zone),
        "params_policy": params_policy(d),
    }
