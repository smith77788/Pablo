"""Честный учёт операции: объём, допуск и непересекающиеся состояния целей.

ЗАЧЕМ. Владелец видел у операции два числа — «обработано N из M» и «ошибок K»,
— и оба врали в разные стороны. Необработанные цели (исполнитель остановился,
не дойдя до них) не попадали никуда и выглядели как «ничего не случилось»;
принятая Telegram жалоба считалась тем же «✅», что и подтверждённый результат;
аккаунты, которые защитные гейты выкинули из выбора ДО запуска, просто
исчезали из числа «выбрано». А после уборки журнала (30 суток) или кнопки
«Очистить» история операции пропадала целиком — вместе с причинами отказов.

МОДЕЛЬ (её же читает экран операции — `counters()` вызывается как есть):

  selection  — объём и допуск, ДО исполнения:
      selected   выбрано целей
      admitted   допущено к выполнению
      excluded   исключено до запуска (с причинами)
  states     — внутри допущенного, каждая цель ровно в одном состоянии:
      pending           ожидает
      running           выполняется (отметка «до действия» без исхода, пока
                        операция жива)
      done              выполнена
      deferred          отложена (Telegram попросил паузу, операция жива)
      failed            завершилась ошибкой — с понятной причиной
      needs_reconcile   исход требует сверки: действие могло уйти, а
                        подтверждения нет; слепо НЕ повторяется
      cancelled_before  отменена до выполнения (включая цели, до которых
                        операция не дошла, — это не ошибки)
      skipped           закрыта без действия (уже сделано прошлым прогоном,
                        адресат отказался и т.п.)

  Инвариант: sum(states) == admitted. Он держится ПОСТРОЕНИЕМ (admitted
  считается как сумма), а `invariant_ok` в ответе — контроль для экрана и
  тестов.

  Правила честности:
    * необработанная цель — никогда не ошибка;
    * принятый запрос — не подтверждённый результат: для типов из
      `ACCEPTED_ONLY_TYPES` выполнение считается в `done_breakdown.accepted`,
      а не в `confirmed`;
    * цель судится по ПОСЛЕДНЕЙ строке журнала — упавшая на первой попытке и
      выполненная на второй цель выполнена, а не «и то, и другое».

ГРАНУЛЯРНОСТЬ. Большинство исполнителей пишет журнал по целям
(`operation_log`), и тогда учёт поцелевой (`granularity="target"`). Есть
исполнители, которые журнала не пишут; у них известны только итоговые ok/failed
из `result` и `done_items`. Тогда учёт агрегатный: обработанное без известного
исхода честно уходит в «нужна сверка», а не в успех.

Журнал → состояние (последняя строка цели):
    ok                  → done
    skip / skipped      → skipped
    excluded            → исключена до запуска (в selection, не в states)
    started / attempt   → running у живой операции, needs_reconcile у
                          завершённой (действие могло уйти — см. pin_last_post)
    flagged             → done (проверка контента нашла нарушение — это исход)
    unconfirmed         → needs_reconcile (повтор не делался: прошлая попытка
                          могла уйти)
    flood_wait          → deferred у живой, failed у завершённой
    error               → failed (флуд у живой операции → deferred)

ХРАНЕНИЕ. Живой учёт считается из `operation_log`. Завершённая операция
снимается в `operation_outcomes` + `operation_outcome_targets` (schema_v395):
без внешних ключей на очередь и на аккаунты, с подписью аккаунта на момент
снимка. Поэтому история и причины переживают уборку журнала, «Очистить»,
удаление аккаунта и отвязку ресурса от проекта.

Модуль делится на чистую часть (без БД — `counters`, `target_states`,
`accounts_summary`, `filter_targets`, `retry_plan`) и тонкий слой чтения/
записи ниже неё.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Iterable

log = logging.getLogger(__name__)

# ── Словарь состояний ───────────────────────────────────────────────────────

PENDING = "pending"
RUNNING = "running"
DONE = "done"
DEFERRED = "deferred"
FAILED = "failed"
NEEDS_RECONCILE = "needs_reconcile"
CANCELLED_BEFORE = "cancelled_before"
SKIPPED = "skipped"

STATES: tuple[str, ...] = (
    PENDING, RUNNING, DONE, DEFERRED, FAILED, NEEDS_RECONCILE,
    CANCELLED_BEFORE, SKIPPED,
)

STATE_LABELS: dict[str, str] = {
    PENDING: "Ожидают",
    RUNNING: "Выполняются",
    DONE: "Выполнены",
    DEFERRED: "Отложены",
    FAILED: "Завершились ошибкой",
    NEEDS_RECONCILE: "Исход требует сверки",
    CANCELLED_BEFORE: "Отменены до выполнения",
    SKIPPED: "Пропущены",
}

# Служебные строки журнала — не цели (выдача админки, промоут-трюк, фолбэк
# ссылкой). Тот же список, что operation_bus.REAL_TARGET_SQL; держим копией,
# чтобы модуль оставался без зависимостей, а совпадение стережёт тест.
SERVICE_TARGETS = frozenset({"promote", "promote_trick", "link_fallback"})

# Операции, у которых «ok» означает лишь «Telegram принял запрос», а исход
# (заблокирован ли объект жалобы) системе не виден. Их выполнение не
# называется подтверждённым.
ACCEPTED_ONLY_TYPES = frozenset({"mass_report", "report_peer", "strike"})

# Операции-жалобы: для истории жалоб и группировки по объекту.
REPORT_TYPES = ACCEPTED_ONLY_TYPES

_LIVE = frozenset({"pending", "running", "paused", "scheduled", "waiting_approval"})
_TERMINAL = frozenset({"done", "partial", "failed", "cancelled"})

# ── Причины ─────────────────────────────────────────────────────────────────
# Подписи пишутся по-русски НА СЕРВЕРЕ: экран показывает label как есть.

REASON_LABELS: dict[str, str] = {
    "flood": "Telegram попросил паузу (FloodWait)",
    "peer_flood": "Аккаунт ограничен Telegram за частые действия (PeerFlood)",
    "dead_session": "Сессия аккаунта недействительна или аккаунт заблокирован",
    "privacy": "Настройки приватности адресата запрещают действие",
    "not_found": "Telegram не нашёл объект — проверьте ссылку или имя",
    "no_access": "Нет доступа: канал закрыт или нужны права",
    "network": "Сбой сети или прокси",
    "timeout": "Telegram не ответил вовремя",
    "already": "Уже сделано раньше",
    "cooldown": "Аккаунт на паузе после FloodWait",
    "spamblock": "Спамблок, бан или заморозка аккаунта",
    "quarantine": "Риск-пульс: недавние ограничения аккаунта",
    "busy": "Аккаунт занят другой операцией",
    "no_session": "Нет активной сессии",
    "unknown": "Не ваш или не найден",
    "not_reached": "Операция закончилась, не дойдя до цели",
    "cancelled": "Операция отменена до выполнения",
    "attempt_unconfirmed": "Действие начато, подтверждения нет — проверьте вручную",
    "unjournaled": "Исполнитель не записал исход этой цели",
    "prior_run": "Сделано прошлым прогоном",
    "other": "Ошибка без известной причины",
}

_REASON_PATTERNS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (code, re.compile(pat, re.IGNORECASE)) for code, pat in (
        ("peer_flood", r"peer.?flood|флуд-ограничени|ограничен telegram"),
        ("flood", r"flood.?wait|floodwait|попросил подождать|просит подождать|"
                  r"slowmode|too many requests|слишком много запросов"),
        ("dead_session", r"auth_?key_unregistered|session.?(revoked|expired)|"
                         r"user_?deactivated|deactivated|сессия .*недействительн|"
                         r"вход в аккаунт отозван|удалён или заблокирован|banned"),
        ("privacy", r"privacy|приватност"),
        ("not_found", r"cannot find any entity|не найден|no user has|"
                      r"username.*(invalid|not occupied)|не узнал адресата|"
                      r"invalid peer|такого имени"),
        ("no_access", r"private|lack permission|admin privileges|write forbidden|"
                      r"закрыт|нужны права|запрещено писать"),
        ("timeout", r"timeout|timed out|не ответил"),
        ("network", r"connection|socks|proxy|прокси|ошибка сети|network|"
                    r"не удалось подключиться|соединение"),
        ("already", r"already|уже (состоит|в группе|отправ|подан)"),
    )
)

_EXCLUDED_CODE = re.compile(r"^\[([a-z_]{1,32})\]\s*(.*)$", re.DOTALL)
_ACC_IN_TARGET = re.compile(r"^acc#(\d{1,19})$")
_ACC_IN_MESSAGE = re.compile(r"акк(?:аунт)?\s*#?\s*(\d{1,19})", re.IGNORECASE)


def classify_reason(message: Any) -> str:
    """Код причины по тексту журнала. Неизвестное — 'other', а не молчание."""
    text = str(message or "")
    if not text.strip():
        return "other"
    for code, pat in _REASON_PATTERNS:
        if pat.search(text):
            return code
    return "other"


def reason_label(code: str | None, fallback: str | None = None) -> str:
    if code == "skip_other":
        return (fallback or "").strip() or "Закрыта без действия"
    return REASON_LABELS.get(code or "", (fallback or "").strip() or REASON_LABELS["other"])


# ── Мелкие разборщики ───────────────────────────────────────────────────────

def _as_dict(value: Any) -> dict:
    """jsonb приходит из asyncpg СТРОКОЙ — разбираем, мусор → {}."""
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes)) and value:
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _norm_status(status: Any) -> str:
    return str(status or "").strip().lower()


def is_live(op_status: Any) -> bool:
    return _norm_status(op_status) in _LIVE


def account_of(target: Any, message: Any = None) -> int | None:
    """Какой аккаунт отработал цель: сама цель (`acc#7`, у жалоб цель — аккаунт)
    или пометка «акк 7» в сообщении журнала."""
    t = str(target or "").strip()
    m = _ACC_IN_TARGET.match(t)
    if m:
        return int(m.group(1))
    m = _ACC_IN_MESSAGE.search(str(message or ""))
    if m:
        return int(m.group(1))
    return None


def subject_key(op_type: str, params: Any) -> str | None:
    """Ключ группировки по объекту операции. Для жалоб — объект жалобы,
    приведённый к одной форме (`@Name`, `t.me/name`, `https://t.me/name/5`
    — один объект `name`)."""
    p = _as_dict(params)
    raw = p.get("target") or p.get("peer") or p.get("link") or ""
    s = str(raw).strip().lower()
    if not s:
        return None
    s = re.sub(r"^https?://", "", s)
    s = re.sub(r"^(www\.)?(t|telegram)\.(me|dog)/", "", s)
    s = s.lstrip("@").strip("/")
    if s.startswith("s/"):
        s = s[2:]
    s = s.split("?")[0]
    # Ссылка на сообщение: name/123 → объект name (сообщения — деталь жалобы).
    if not s.startswith("+") and not s.startswith("joinchat"):
        s = s.split("/")[0]
    return s[:128] or None


# ── Поцелевое состояние ─────────────────────────────────────────────────────

def _row_state(status: str, message: Any, live: bool) -> tuple[str | None, str | None]:
    """(состояние, код причины) по одной строке журнала. None — не состояние
    цели (строка исключения)."""
    if status == "ok":
        return DONE, None
    if status in ("skip", "skipped"):
        if "прошл" in str(message or "").lower():
            return SKIPPED, "prior_run"
        code = classify_reason(message)
        # Пропуск — не ошибка: неизвестная причина пропуска подписывается
        # текстом журнала, а не «ошибкой без причины».
        return SKIPPED, (code if code != "other" else "skip_other")
    if status == "excluded":
        return None, None
    if status in ("started", "attempt"):
        return (RUNNING, None) if live else (NEEDS_RECONCILE, "attempt_unconfirmed")
    if status == "flagged":
        # Проверка контента: цель обработана, найдено нарушение — это исход.
        return DONE, None
    if status == "unconfirmed":
        # Исполнитель сам отказался повторять цель с неподтверждённым исходом.
        return NEEDS_RECONCILE, "attempt_unconfirmed"
    if status == "flood_wait":
        return (DEFERRED if live else FAILED), "flood"
    # error и всё неизвестное — провал с причиной; флуд у живой операции —
    # отсрочка, а не провал: операция к цели ещё вернётся.
    code = classify_reason(message)
    if live and code == "flood":
        return DEFERRED, code
    return FAILED, code


def target_states(op_row: dict, log_rows: Iterable[dict]) -> dict:
    """Состояние каждой цели операции по её журналу.

    Возвращает {"targets": {key: {...}}, "excluded": {key: {...}}}. Порядок
    целей — порядок первого появления в журнале (то есть порядок обхода).
    """
    live = is_live(op_row.get("status"))
    rows = sorted(
        (dict(r) for r in (log_rows or [])),
        key=lambda r: (_int(r.get("id")) or 0),
    )
    targets: dict[str, dict] = {}
    excluded: dict[str, dict] = {}
    for r in rows:
        key = str(r.get("target") or "").strip()
        if not key or key in SERVICE_TARGETS:
            continue
        status = _norm_status(r.get("status"))
        message = r.get("message")
        if status == "excluded":
            if key in targets:
                # Исключение после работы по цели — не исключение до запуска.
                continue
            m = _EXCLUDED_CODE.match(str(message or ""))
            code = m.group(1) if m else classify_reason(message)
            text = (m.group(2) if m else str(message or "")).strip()
            excluded[key] = {
                "key": key, "reason_code": code,
                "reason": reason_label(code, text or None),
                "account_id": account_of(key, message),
            }
            continue
        state, code = _row_state(status, message, live)
        excluded.pop(key, None)
        cur = targets.get(key)
        if cur is None:
            cur = targets[key] = {
                "key": key, "attempts": 0, "account_id": None, "step": r.get("step_num"),
                "first_at": r.get("created_at"),
            }
        cur["attempts"] += 0 if status in ("started", "attempt") else 1
        cur["state"] = state
        cur["status_raw"] = status
        cur["reason_code"] = code
        cur["message"] = (str(message)[:200] if message is not None else None)
        cur["last_at"] = r.get("created_at")
        acc = account_of(key, message)
        if acc is not None:
            cur["account_id"] = acc
    for t in targets.values():
        t["attempts"] = max(1, t["attempts"])
        code = t.get("reason_code")
        if t["state"] in (FAILED, NEEDS_RECONCILE, SKIPPED, DEFERRED):
            t["reason"] = reason_label(code, t.get("message"))
        else:
            t["reason"] = None
    return {"targets": targets, "excluded": excluded}


def _empty_states() -> dict[str, int]:
    return {s: 0 for s in STATES}


def _selection_from_result(result: dict) -> dict:
    sel = result.get("ledger") if isinstance(result.get("ledger"), dict) else {}
    return sel


def counters(op_row: dict, log_rows: Iterable[dict], *, now: datetime | None = None) -> dict:
    """Честные счётчики операции. Чистая функция: строки operation_queue и
    operation_log на входе, словарь для экрана на выходе (формат — в
    докстринге модуля)."""
    op = dict(op_row or {})
    status = _norm_status(op.get("status"))
    live = status in _LIVE
    result = _as_dict(op.get("result"))
    op_type = str(op.get("op_type") or "")
    total = _int(op.get("total_items"))
    done_items = _int(op.get("done_items"))

    ts = target_states(op, log_rows)
    targets, excluded = ts["targets"], ts["excluded"]
    states = _empty_states()
    reasons: dict[str, int] = {}

    if targets:
        granularity = "target"
        for t in targets.values():
            states[t["state"]] += 1
            if t["state"] == FAILED:
                reasons[t["reason_code"] or "other"] = reasons.get(t["reason_code"] or "other", 0) + 1
        processed = sum(1 for t in targets.values() if t["state"] != RUNNING)
        # Обработано счётчиком прогресса, но без строки журнала: исход
        # неизвестен — это сверка, а не успех и не ошибка.
        unjournaled = max(0, done_items - processed)
        if total:
            unjournaled = min(unjournaled, max(0, total - len(targets)))
        states[NEEDS_RECONCILE] += unjournaled
        seen = len(targets) + unjournaled
    else:
        granularity = "aggregate"
        ok = _int(result.get("ok"))
        failed = _int(result.get("failed") if "failed" in result else result.get("fail"))
        skipped = _int(result.get("skipped"))
        states[DONE] = ok
        states[FAILED] = failed
        states[SKIPPED] = skipped
        known = ok + failed + skipped
        # done_items, превышающий известные исходы, — обработано без исхода.
        states[NEEDS_RECONCILE] = max(0, done_items - known)
        if failed:
            reasons["other"] = failed
        seen = known + states[NEEDS_RECONCILE]

    # Необработанный остаток — НЕ ошибка. У живой операции он ждёт (или
    # отложен целиком, если операция переставлена на время); у завершённой —
    # отменён до выполнения.
    rest = max(0, total - seen)
    if rest:
        if live:
            sched = op.get("scheduled_for")
            _now = now or datetime.now(timezone.utc)
            deferred_whole = (
                status == "pending" and seen > 0 and isinstance(sched, datetime)
                and sched.tzinfo is not None and sched > _now)
            states[DEFERRED if deferred_whole else PENDING] += rest
        else:
            states[CANCELLED_BEFORE] += rest

    admitted = sum(states.values())

    sel = _selection_from_result(result)
    excluded_reasons: dict[str, int] = {}
    for e in excluded.values():
        excluded_reasons[e["reason_code"]] = excluded_reasons.get(e["reason_code"], 0) + 1
    n_excluded = len(excluded)
    if not excluded and isinstance(sel.get("excluded_reasons"), dict):
        for code, n in sel["excluded_reasons"].items():
            if _int(n):
                excluded_reasons[str(code)] = _int(n)
        n_excluded = sum(excluded_reasons.values())
    selected = max(_int(sel.get("selected")), admitted + n_excluded)

    accepted_only = op_type in ACCEPTED_ONLY_TYPES
    done_n = states[DONE]
    out_states = {
        s: {"count": states[s], "label": STATE_LABELS[s], "filter": s} for s in STATES
    }
    return {
        "granularity": granularity,
        "selection": {
            "selected": selected,
            "admitted": admitted,
            "excluded": n_excluded,
            "excluded_reasons": [
                {"code": c, "label": reason_label(c), "count": n}
                for c, n in sorted(excluded_reasons.items(), key=lambda kv: (-kv[1], kv[0]))
            ],
        },
        "states": out_states,
        "done_breakdown": {
            "confirmed": 0 if accepted_only else done_n,
            "accepted": done_n if accepted_only else 0,
        },
        "failure_reasons": [
            {"code": c, "label": reason_label(c), "count": n}
            for c, n in sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "invariant_ok": sum(states.values()) == admitted,
    }


def state_counts(c: dict) -> dict[str, int]:
    """Плоские числа по состояниям из ответа `counters`."""
    return {s: int(v["count"]) for s, v in (c.get("states") or {}).items()}


# ── Аккаунты ────────────────────────────────────────────────────────────────

def account_label(row: Any) -> str:
    """Подпись аккаунта так же, как в журнале операции: имя → @ник → телефон."""
    r = dict(row or {})
    name = str(r.get("first_name") or "").strip()
    if name:
        return name[:64]
    if r.get("username"):
        return "@" + str(r["username"])[:63]
    if r.get("phone"):
        return str(r["phone"])[:32]
    return f"#{r.get('id')}"


def accounts_summary(op_row: dict, log_rows: Iterable[dict],
                     labels: dict[int, str] | None = None) -> list[dict]:
    """Статус по каждому аккаунту операции: сколько целей в каком состоянии,
    последняя причина неудачи; исключённые до запуска — с причиной."""
    ts = target_states(op_row, log_rows)
    labels = labels or {}
    per: dict[int, dict] = {}

    def _slot(aid: int) -> dict:
        if aid not in per:
            per[aid] = {"account_id": aid, "label": labels.get(aid) or f"#{aid}",
                        "admitted": True, "states": _empty_states(),
                        "last_reason": None, "excluded_reason": None}
        return per[aid]

    for t in ts["targets"].values():
        aid = t.get("account_id")
        if aid is None:
            continue
        s = _slot(aid)
        s["states"][t["state"]] += 1
        if t["state"] in (FAILED, NEEDS_RECONCILE, DEFERRED):
            s["last_reason"] = t.get("reason")
    for e in ts["excluded"].values():
        aid = e.get("account_id")
        if aid is None or aid in per:
            continue
        s = _slot(aid)
        s["admitted"] = False
        s["excluded_reason"] = e["reason"]
    out = []
    for s in per.values():
        st = s["states"]
        if not s["admitted"]:
            verdict = "excluded"
        elif st[FAILED] and not st[DONE]:
            verdict = "failed"
        elif st[NEEDS_RECONCILE]:
            verdict = "needs_reconcile"
        elif st[RUNNING]:
            verdict = "running"
        elif st[FAILED]:
            verdict = "partial"
        elif st[DEFERRED]:
            verdict = "deferred"
        else:
            verdict = "ok"
        s["verdict"] = verdict
        s["verdict_label"] = ACCOUNT_VERDICT_LABELS[verdict]
        out.append(s)
    out.sort(key=lambda s: (ACCOUNT_VERDICT_ORDER.index(s["verdict"]), s["account_id"]))
    return out


ACCOUNT_VERDICT_LABELS = {
    "failed": "Не сработал",
    "needs_reconcile": "Нужна сверка",
    "running": "В работе",
    "partial": "Частично",
    "deferred": "Пауза Telegram",
    "ok": "Сработал",
    "excluded": "Исключён до запуска",
}
ACCOUNT_VERDICT_ORDER = ("failed", "needs_reconcile", "running", "partial",
                         "deferred", "ok", "excluded")


# ── Список целей, фильтры, повтор ───────────────────────────────────────────

def target_list(op_row: dict, log_rows: Iterable[dict],
                labels: dict[int, str] | None = None) -> list[dict]:
    """Плоский список целей для экрана: допущенные с состоянием и исключённые."""
    ts = target_states(op_row, log_rows)
    labels = labels or {}
    out = []
    for t in ts["targets"].values():
        aid = t.get("account_id")
        out.append({
            "key": t["key"], "state": t["state"], "state_label": STATE_LABELS[t["state"]],
            "admitted": True, "account_id": aid,
            "account_label": (labels.get(aid) or f"#{aid}") if aid is not None else None,
            "attempts": t["attempts"], "reason_code": t.get("reason_code"),
            "reason": t.get("reason"), "message": t.get("message"),
            "last_at": t.get("last_at"),
            # Неопределённый исход не повторяется вслепую — экран показывает
            # «Нужна сверка» без кнопки повтора.
            "retryable": t["state"] == FAILED,
        })
    for e in ts["excluded"].values():
        aid = e.get("account_id")
        out.append({
            "key": e["key"], "state": "excluded", "state_label": "Исключена до запуска",
            "admitted": False, "account_id": aid,
            "account_label": (labels.get(aid) or f"#{aid}") if aid is not None else None,
            "attempts": 0, "reason_code": e["reason_code"], "reason": e["reason"],
            "message": None, "last_at": None, "retryable": False,
        })
    return out


FILTER_STATES = frozenset(STATES) | {"excluded"}


def filter_targets(items: list[dict], *, state: str | None = None, q: str | None = None,
                   account_id: int | None = None) -> list[dict]:
    """Фильтр списка целей: состояние (ключ из `counters.states[*].filter`),
    поиск по цели/причине/аккаунту, конкретный аккаунт."""
    needle = (q or "").strip().lstrip("@").lower()
    out = []
    for it in items:
        if state and it["state"] != state:
            continue
        if account_id is not None and it.get("account_id") != account_id:
            continue
        if needle:
            hay = " ".join(str(it.get(k) or "") for k in
                           ("key", "reason", "message", "account_label")).lower()
            if needle not in hay:
                continue
        out.append(it)
    return out


def retry_plan(op_row: dict, log_rows: Iterable[dict]) -> dict:
    """Что повторит «Повторить упавшие»: только FAILED и цели, до которых
    операция не дошла (`cancelled_before` у завершённой). «Нужна сверка» не
    повторяется — действие могло уже уйти."""
    c = counters(op_row, log_rows)
    ts = target_states(op_row, log_rows)
    failed_keys = [k for k, t in ts["targets"].items() if t["state"] == FAILED]
    reconcile_keys = [k for k, t in ts["targets"].items() if t["state"] == NEEDS_RECONCILE]
    st = state_counts(c)
    return {
        "failed_keys": failed_keys,
        "retry_count": st[FAILED] + st[CANCELLED_BEFORE],
        "not_reached": st[CANCELLED_BEFORE],
        "needs_reconcile": st[NEEDS_RECONCILE],
        "reconcile_keys": reconcile_keys,
        "live": is_live(op_row.get("status")),
    }


# ── Слой БД ─────────────────────────────────────────────────────────────────

_OP_COLS = ("id, owner_id, op_type, status, label, params, result, total_items, "
            "done_items, created_at, started_at, finished_at, scheduled_for")


async def _account_labels(pool, owner_id: int, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = await pool.fetch(
        "SELECT id, first_name, username, phone FROM tg_accounts "
        "WHERE owner_id=$1 AND id = ANY($2::bigint[])", owner_id, sorted(ids))
    return {int(r["id"]): account_label(r) for r in (rows or [])}


def _account_ids(log_rows: Iterable[dict]) -> set[int]:
    out = set()
    for r in log_rows or []:
        aid = account_of(r.get("target"), r.get("message"))
        if aid is not None:
            out.add(aid)
    return out


def _subject(op_type: str, params: dict) -> str | None:
    for k in ("target", "peer", "link"):
        v = params.get(k)
        if v:
            return str(v)[:200]
    return None


async def load(pool, op_id: int, owner_id: int) -> dict | None:
    """Учёт одной операции владельца. Живая/неубранная — из журнала; иначе —
    из снимка. None — у владельца такой операции нет и не было."""
    op = await pool.fetchrow(
        f"SELECT {_OP_COLS}, journal_pruned FROM operation_queue WHERE id=$1 AND owner_id=$2",
        op_id, owner_id)
    if op is not None and not op["journal_pruned"]:
        op_d = dict(op)
        rows = [dict(r) for r in await pool.fetch(
            "SELECT id, step_num, target, status, message, created_at FROM operation_log "
            "WHERE op_id=$1 ORDER BY id", op_id)]
        labels = await _account_labels(pool, owner_id, _account_ids(rows))
        params = _as_dict(op_d.get("params"))
        return {
            "source": "journal",
            "op": _public_op(op_d, params),
            "counters": counters(op_d, rows),
            "targets": target_list(op_d, rows, labels),
            "accounts": accounts_summary(op_d, rows, labels),
            "retry": retry_plan(op_d, rows),
        }
    snap = await pool.fetchrow(
        "SELECT * FROM operation_outcomes WHERE op_id=$1 AND owner_id=$2", op_id, owner_id)
    if snap is None:
        return None
    trows = await pool.fetch(
        "SELECT target_key, state, admitted, account_id, account_label, reason_code, "
        "reason_text, attempts, last_at FROM operation_outcome_targets "
        "WHERE op_id=$1 AND owner_id=$2 ORDER BY admitted DESC, target_key", op_id, owner_id)
    return _from_snapshot(dict(snap), [dict(t) for t in trows],
                          live_status=(op["status"] if op is not None else None))


def _public_op(op: dict, params: dict) -> dict:
    return {
        "id": op.get("id"), "op_type": op.get("op_type"), "status": op.get("status"),
        "label": op.get("label"), "subject": _subject(str(op.get("op_type") or ""), params),
        "subject_key": subject_key(str(op.get("op_type") or ""), params),
        "reason": params.get("reason"),
        "created_at": op.get("created_at"), "started_at": op.get("started_at"),
        "finished_at": op.get("finished_at"),
    }


def _from_snapshot(snap: dict, trows: list[dict], live_status=None) -> dict:
    targets = []
    for t in trows:
        st = t["state"] if t["admitted"] else "excluded"
        targets.append({
            "key": t["target_key"], "state": st,
            "state_label": STATE_LABELS.get(st, "Исключена до запуска"),
            "admitted": bool(t["admitted"]), "account_id": t["account_id"],
            "account_label": t["account_label"], "attempts": int(t["attempts"] or 0),
            "reason_code": t["reason_code"], "reason": t["reason_text"],
            "message": None, "last_at": t["last_at"], "retryable": st == FAILED,
        })
    per: dict[int, dict] = {}
    for t in targets:
        aid = t["account_id"]
        if aid is None:
            continue
        s = per.setdefault(aid, {"account_id": aid, "label": t["account_label"] or f"#{aid}",
                                 "admitted": t["admitted"], "states": _empty_states(),
                                 "last_reason": None, "excluded_reason": None})
        if t["admitted"]:
            s["admitted"] = True
            s["states"][t["state"]] += 1
            if t["state"] in (FAILED, NEEDS_RECONCILE, DEFERRED):
                s["last_reason"] = t["reason"]
        else:
            s["excluded_reason"] = t["reason"]
    accounts = []
    for s in per.values():
        st = s["states"]
        verdict = ("excluded" if not s["admitted"] else "failed" if st[FAILED] and not st[DONE]
                   else "needs_reconcile" if st[NEEDS_RECONCILE] else "partial" if st[FAILED]
                   else "ok")
        s["verdict"], s["verdict_label"] = verdict, ACCOUNT_VERDICT_LABELS[verdict]
        accounts.append(s)
    accounts.sort(key=lambda s: (ACCOUNT_VERDICT_ORDER.index(s["verdict"]), s["account_id"]))
    c = _as_dict(snap.get("counters"))
    st = {k: int((v or {}).get("count", 0)) for k, v in (c.get("states") or {}).items()}
    return {
        "source": "snapshot",
        "op": {
            "id": snap["op_id"], "op_type": snap["op_type"],
            "status": live_status or snap["status"], "label": snap["label"],
            "subject": snap["subject"], "subject_key": snap["subject_key"],
            "reason": snap["reason"], "created_at": snap["created_at"],
            "started_at": snap["started_at"], "finished_at": snap["finished_at"],
        },
        "counters": c,
        "targets": targets,
        "accounts": accounts,
        "retry": {
            "failed_keys": [t["key"] for t in targets if t["state"] == FAILED],
            "retry_count": st.get(FAILED, 0) + st.get(CANCELLED_BEFORE, 0),
            "not_reached": st.get(CANCELLED_BEFORE, 0),
            "needs_reconcile": st.get(NEEDS_RECONCILE, 0),
            "reconcile_keys": [t["key"] for t in targets if t["state"] == NEEDS_RECONCILE],
            "live": False,
        },
    }


async def snapshot(pool, op_id: int) -> bool:
    """Снять итог завершённой операции в долговечные таблицы.

    Идемпотентно (UPSERT, поцелевые строки заменяются целиком в одной
    транзакции). Живую операцию не снимает: её учёт меняется. Возвращает
    True, если снимок записан или уже актуален."""
    op = await pool.fetchrow(
        f"SELECT {_OP_COLS}, journal_pruned FROM operation_queue WHERE id=$1", op_id)
    if op is None:
        return False
    op_d = dict(op)
    if is_live(op_d.get("status")):
        return False
    if op_d.get("journal_pruned"):
        # Журнала уже нет — переснимать нечего; прежний снимок остаётся.
        return bool(await pool.fetchval(
            "SELECT 1 FROM operation_outcomes WHERE op_id=$1", op_id))
    owner_id = int(op_d["owner_id"])
    rows = [dict(r) for r in await pool.fetch(
        "SELECT id, step_num, target, status, message, created_at FROM operation_log "
        "WHERE op_id=$1 ORDER BY id", op_id)]
    labels = await _account_labels(pool, owner_id, _account_ids(rows))
    params = _as_dict(op_d.get("params"))
    c = counters(op_d, rows)
    items = target_list(op_d, rows, labels)
    try:
        from services import op_params_view
        params_view = op_params_view.describe(op_d.get("op_type"), params)
    except Exception:
        params_view = []
    result = _as_dict(op_d.get("result"))
    project_id = params.get("project_id")
    try:
        project_id = int(project_id) if project_id is not None else None
    except (TypeError, ValueError):
        project_id = None
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO operation_outcomes
                     (op_id, owner_id, op_type, label, status, subject, subject_key, reason,
                      project_id, params_view, counters, summary, created_at, started_at,
                      finished_at, snapshot_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11::jsonb,$12,$13,$14,$15,now())
                   ON CONFLICT (op_id) DO UPDATE SET
                     status=EXCLUDED.status, label=EXCLUDED.label,
                     counters=EXCLUDED.counters, summary=EXCLUDED.summary,
                     params_view=EXCLUDED.params_view, finished_at=EXCLUDED.finished_at,
                     snapshot_at=now()""",
                op_id, owner_id, str(op_d.get("op_type") or ""), op_d.get("label"),
                str(op_d.get("status") or ""),
                _subject(str(op_d.get("op_type") or ""), params),
                subject_key(str(op_d.get("op_type") or ""), params),
                (str(params.get("reason"))[:64] if params.get("reason") else None),
                project_id,
                json.dumps(params_view, ensure_ascii=False, default=str),
                json.dumps(c, ensure_ascii=False, default=str),
                (str(result.get("summary") or result.get("reason") or "")[:1000] or None),
                op_d.get("created_at"), op_d.get("started_at"), op_d.get("finished_at"))
            await conn.execute(
                "DELETE FROM operation_outcome_targets WHERE op_id=$1", op_id)
            if items:
                await conn.executemany(
                    """INSERT INTO operation_outcome_targets
                         (op_id, owner_id, target_key, state, admitted, account_id,
                          account_label, reason_code, reason_text, attempts, last_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                    [(op_id, owner_id, it["key"][:200],
                      it["state"] if it["admitted"] else CANCELLED_BEFORE,
                      it["admitted"], it["account_id"], it["account_label"],
                      it["reason_code"], (it["reason"] or None), int(it["attempts"] or 0),
                      it["last_at"]) for it in items])
    return True


async def snapshot_soft(pool, op_id: int) -> None:
    """Снимок, который не может помешать вызывающему (закрытие операции)."""
    try:
        await snapshot(pool, op_id)
    except Exception:
        log.warning("op_ledger: снимок итога op=%s не записан", op_id, exc_info=True)


async def snapshot_before_removal(pool, op_ids: list[int]) -> list[int]:
    """Снять итоги ПЕРЕД удалением журнала/операций. Возвращает id, для
    которых снимок есть: удалять можно только их, иначе история пропадёт."""
    kept: list[int] = []
    for oid in op_ids or []:
        try:
            if await snapshot(pool, int(oid)):
                kept.append(int(oid))
        except Exception:
            log.warning("op_ledger: снимок перед уборкой op=%s не записан", oid, exc_info=True)
    return kept


# ── История жалоб ───────────────────────────────────────────────────────────

HISTORY_PERIODS = (1, 7, 30, 90, 365)


async def report_history(pool, owner_id: int, *, q: str | None = None,
                         status: str | None = None, days: int | None = None,
                         op_type: str | None = None, subject: str | None = None,
                         group_by_subject: bool = False,
                         limit: int = 30, offset: int = 0) -> dict:
    """История жалоб владельца: и живые операции, и снимки уже убранных.

    Каждая строка — одна операция-жалоба с объектом, причиной, числом
    аккаунтов и честными счётчиками. `group_by_subject` сворачивает историю по
    объекту жалобы: сколько раз жаловались, когда последний раз, сколько
    жалоб принято/не прошло суммарно."""
    types = sorted(REPORT_TYPES if not op_type else {op_type} & REPORT_TYPES)
    if not types:
        return {"items": [], "total": 0, "groups": []}
    # Источник истории — объединение очереди (с журналом) и снимков: операция,
    # убранная из очереди, остаётся в снимке; дубликаты снимаются по op_id.
    rows = await pool.fetch(
        f"""SELECT oq.id AS op_id, oq.op_type, oq.status, oq.label, oq.params,
                   oq.result, oq.total_items, oq.done_items, oq.created_at,
                   oq.finished_at, oq.scheduled_for, oq.journal_pruned,
                   oo.counters AS snap_counters
              FROM operation_queue oq
              LEFT JOIN operation_outcomes oo ON oo.op_id = oq.id
             WHERE oq.owner_id=$1 AND oq.op_type = ANY($2::text[])
               AND ($3::int IS NULL OR oq.created_at >= now() - make_interval(days => $3))
             ORDER BY oq.created_at DESC
             LIMIT 2000""",
        owner_id, types, days)
    snaps = await pool.fetch(
        """SELECT op_id, op_type, status, label, subject, subject_key, reason,
                  counters, created_at, finished_at
             FROM operation_outcomes
            WHERE owner_id=$1 AND op_type = ANY($2::text[])
              AND ($3::int IS NULL OR created_at >= now() - make_interval(days => $3))
              AND NOT EXISTS (SELECT 1 FROM operation_queue q
                               WHERE q.id = operation_outcomes.op_id AND q.owner_id=$1)
            ORDER BY created_at DESC
            LIMIT 2000""",
        owner_id, types, days)
    live_ids = [int(r["op_id"]) for r in rows
                if not r["journal_pruned"] and r["snap_counters"] is None]
    logs: dict[int, list[dict]] = {}
    if live_ids:
        for lr in await pool.fetch(
                "SELECT l.op_id, l.id, l.step_num, l.target, l.status, l.message, l.created_at "
                "FROM operation_log l JOIN operation_queue q ON q.id=l.op_id AND q.owner_id=$2 "
                "WHERE l.op_id = ANY($1::bigint[]) ORDER BY l.id", live_ids, owner_id):
            logs.setdefault(int(lr["op_id"]), []).append(dict(lr))
    items: list[dict] = []
    for r in rows:
        d = dict(r)
        params = _as_dict(d.get("params"))
        if d["snap_counters"] is not None and not is_live(d["status"]):
            c = _as_dict(d["snap_counters"])
        else:
            c = counters(d, logs.get(int(d["op_id"]), []))
        items.append(_history_item(
            int(d["op_id"]), d["op_type"], d["status"], d["label"],
            _subject(d["op_type"], params), subject_key(d["op_type"], params),
            params.get("reason"), c, d["created_at"], d["finished_at"], stored=True))
    for s in snaps:
        d = dict(s)
        items.append(_history_item(
            int(d["op_id"]), d["op_type"], d["status"], d["label"], d["subject"],
            d["subject_key"], d["reason"], _as_dict(d["counters"]),
            d["created_at"], d["finished_at"], stored=False))
    items.sort(key=lambda it: (it["created_at"] is not None, it["created_at"]), reverse=True)

    needle = (q or "").strip().lstrip("@").lower()
    if needle:
        items = [it for it in items if needle in " ".join(
            str(it.get(k) or "") for k in ("subject", "subject_key", "label", "reason_label")
        ).lower()]
    if subject:
        sk = subject.strip().lstrip("@").lower()
        items = [it for it in items if (it.get("subject_key") or "") == sk]
    if status:
        items = [it for it in items if it["outcome"] == status or it["status"] == status]

    groups: list[dict] = []
    if group_by_subject:
        by: dict[str, dict] = {}
        for it in items:
            k = it.get("subject_key") or "—"
            g = by.get(k)
            if g is None:
                g = by[k] = {"subject_key": k, "subject": it.get("subject") or k,
                             "operations": 0, "last_at": it["created_at"],
                             "last_op_id": it["op_id"], "accepted": 0, "failed": 0,
                             "needs_reconcile": 0, "accounts": 0, "reasons": []}
            g["operations"] += 1
            g["accepted"] += it["accepted"]
            g["failed"] += it["failed"]
            g["needs_reconcile"] += it["needs_reconcile"]
            g["accounts"] += it["admitted"]
            if it.get("reason_label") and it["reason_label"] not in g["reasons"]:
                g["reasons"].append(it["reason_label"])
        groups = list(by.values())
    total = len(items)
    page = items[offset: offset + limit]
    return {"items": page, "total": total, "groups": groups,
            "page": {"offset": offset, "limit": limit, "has_more": offset + len(page) < total}}


def _report_reason_label(reason: Any) -> str | None:
    if not reason:
        return None
    try:
        from services.reporter_engine import REPORT_REASONS
        return REPORT_REASONS.get(str(reason), (str(reason), ""))[0]
    except Exception:
        return str(reason)


OUTCOME_LABELS = {
    "in_progress": "Идёт",
    "accepted": "Все жалобы приняты",
    "partial": "Часть не прошла",
    "failed": "Ни одна не прошла",
    "needs_reconcile": "Нужна сверка",
    "cancelled": "Отменена",
}


def _history_item(op_id, op_type, status, label, subject, skey, reason, c,
                  created_at, finished_at, *, stored: bool) -> dict:
    st = {k: int((v or {}).get("count", 0)) for k, v in (c.get("states") or {}).items()}
    sel = c.get("selection") or {}
    accepted = st.get(DONE, 0)
    failed = st.get(FAILED, 0)
    reconcile = st.get(NEEDS_RECONCILE, 0)
    if is_live(status):
        outcome = "in_progress"
    elif _norm_status(status) == "cancelled" and not accepted:
        outcome = "cancelled"
    elif reconcile:
        outcome = "needs_reconcile"
    elif accepted and not failed:
        outcome = "accepted"
    elif accepted:
        outcome = "partial"
    else:
        outcome = "failed"
    return {
        "op_id": op_id, "op_type": op_type, "status": status, "label": label,
        "subject": subject, "subject_key": skey,
        "reason": reason, "reason_label": _report_reason_label(reason),
        "selected": int(sel.get("selected") or 0), "admitted": int(sel.get("admitted") or 0),
        "excluded": int(sel.get("excluded") or 0),
        "accepted": accepted, "failed": failed, "needs_reconcile": reconcile,
        "not_reached": st.get(CANCELLED_BEFORE, 0),
        "failure_reasons": c.get("failure_reasons") or [],
        "outcome": outcome, "outcome_label": OUTCOME_LABELS[outcome],
        "created_at": created_at, "finished_at": finished_at,
        # Операция ещё в очереди — её можно повторить кнопкой; убранную —
        # только запустить заново по той же цели.
        "in_queue": stored,
    }
