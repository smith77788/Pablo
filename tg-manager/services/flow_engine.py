"""Конструктор цепочек («🧩 Конструктор»): схема из узлов-модулей, как в n8n.

Зачем. Модули Infragram жили каждый сам по себе: CRM не знала о боте,
бот — о рассылках, а связать «новый заказ → уведомить меня → тег → сделка»
можно было только руками или сценарием одного бота, который ведёт ОДНОГО
человека по шагам списком. Владелец просил конструктор, где модули
добавляются узлами и соединяются линиями в любую цепочку.

Как устроено.
  * Цепочка (flow_definitions.graph) — узлы {id, type, params, x, y} и связи
    {from, out, to}. Выход узла — «main», у условия — «yes»/«no», у любого
    узла-действия ещё «error»: связь из него ловит сбой, иначе сбой
    останавливает прогон.
  * Узлы-запуски (trigger.*): вручную, по расписанию, по событию общей шины
    (services/automation_events.EVENT_LABELS), по входящему вебхуку.
  * Данные идут по цепочке: текст любого поля может содержать {{путь}} —
    {{chat_id}}, {{event.title}}, {{vars.имя}}, {{n3.status}} (выход узла n3).
  * Исполнитель — services/flow_runtime.py. Здесь — каталог узлов, проверка
    схемы и подстановка данных: чистые функции, их проверяют тесты без базы.

ИИ здесь не участвует вовсе: ни один узел не тратит токены (просьба
владельца от 19.12.2026 — тратить токены ИИ минимально).
"""
from __future__ import annotations

import json
import re
from typing import Any

from services.automation_events import EVENT_LABELS

# Пределы одной цепочки. Схема в 40 узлов уже не читается на телефоне, а
# предел шагов прогона ловит петли (событие действия запускает ту же цепочку).
MAX_NODES = 40
MAX_EDGES = 120
MAX_STEPS_PER_RUN = 200
MAX_TEXT = 2000
NAME_MAX = 80
MASS_MIN_INTERVAL_MIN = 60

DEAL_STAGES: dict[str, str] = {
    "lead": "лид", "contact": "контакт", "proposal": "предложение",
    "negotiation": "переговоры", "won": "выиграна", "lost": "проиграна",
}

IF_OPS: dict[str, str] = {
    "eq": "равно", "ne": "не равно", "contains": "содержит",
    "gt": "больше (число)", "lt": "меньше (число)",
    "filled": "заполнено", "empty": "пусто",
}

GROUPS: dict[str, str] = {
    "trigger": "▶️ Запуск", "logic": "🔀 Логика", "action": "⚡ Действия модулей",
}


# Итог операции для узла «Операция завершилась»: ключ → статусы очереди.
OP_OUTCOMES: dict[str, str] = {
    "any": "Любой",
    "done": "Успешно",
    "problem": "С ошибками (частично или провал)",
    "cancelled": "Отменена",
}
_OUTCOME_STATUSES: dict[str, frozenset] = {
    "any": frozenset({"done", "partial", "failed", "cancelled"}),
    "done": frozenset({"done"}),
    "problem": frozenset({"partial", "failed"}),
    "cancelled": frozenset({"cancelled"}),
}
OP_STATUS_RU: dict[str, str] = {
    "done": "успешно", "partial": "частично", "failed": "с ошибкой", "cancelled": "отменена",
}
_OPTYPE_RE = re.compile(r"^[a-z0-9_]{1,48}$")


def _f(key: str, label: str, kind: str = "text", **kw) -> dict:
    d = {"key": key, "label": label, "kind": kind}
    d.update(kw)
    return d


# Каталог узлов. Подписи — по-русски и здесь, на сервере: мини-апп только
# рисует форму по этим полям (правило проекта: подписи пишутся на сервере).
# kind: text | textarea | number | select | bot | workflow | operation | optype.
NODE_TYPES: dict[str, dict] = {
    "trigger.manual": {
        "group": "trigger", "ico": "▶️", "label": "Запуск вручную",
        "desc": "Цепочка запускается кнопкой «Выполнить».",
        "outputs": ["main"], "fields": [],
    },
    "trigger.schedule": {
        "group": "trigger", "ico": "⏰", "label": "По расписанию",
        "desc": "Каждый день в указанное время или каждые N минут.",
        "outputs": ["main"],
        "fields": [
            _f("mode", "Как часто", "select", default="daily",
               options=[["daily", "Каждый день в указанное время"],
                        ["every", "Каждые N минут"]]),
            _f("at", "Время (ЧЧ:ММ, ваш часовой пояс)", default="09:00",
               show_if=["mode", "daily"]),
            _f("minutes", "Каждые, минут (от 5)", "number", default=60,
               min=5, max=10080, show_if=["mode", "every"]),
        ],
    },
    "trigger.event": {
        "group": "trigger", "ico": "⚡", "label": "Событие",
        "desc": "Новый заказ, оплата, сообщение боту, смена этапа сделки и другое.",
        "outputs": ["main"],
        "fields": [
            _f("event", "Что произошло", "select", default="order.created",
               options=[[k, v] for k, v in EVENT_LABELS.items()]),
            _f("bot_id", "Только для бота (пусто — любой)", "bot", optional=True),
        ],
    },
    "trigger.webhook": {
        "group": "trigger", "ico": "🌐", "label": "Входящий вебхук",
        "desc": "Сайт, форма или другая система шлёт POST на адрес цепочки. "
                "Тело запроса доступно как {{event.поле}}.",
        "outputs": ["main"], "fields": [],
    },
    "trigger.operation": {
        "group": "trigger", "ico": "🧰", "label": "Операция завершилась",
        "desc": "Ваша массовая операция закончилась: парсер, инвайт, публикация, "
                "прогрев и другие. Данные: {{event.op_name}}, {{event.status_ru}}, "
                "{{event.done}} из {{event.total}}, {{event.error}} (только общая отметка; детали в журнале операции).",
        "outputs": ["main"],
        "fields": [
            _f("op_type", "Какая операция", "optype", optional=True),
            _f("outcome", "С каким итогом", "select", default="any",
               options=[[k, v] for k, v in OP_OUTCOMES.items()]),
        ],
    },
    "logic.if": {
        "group": "logic", "ico": "🔀", "label": "Условие",
        "desc": "Две ветки: «да» и «нет».",
        "outputs": ["yes", "no"],
        "fields": [
            _f("value", "Что проверяем", default="{{event.amount}}"),
            _f("op", "Как сравнить", "select", default="eq",
               options=[[k, v] for k, v in IF_OPS.items()]),
            _f("compare", "С чем сравнить", optional=True,
               hide_if=["op", "filled", "empty"]),
        ],
    },
    "logic.delay": {
        "group": "logic", "ico": "⏳", "label": "Пауза",
        "desc": "Дальше цепочка пойдёт через указанное время.",
        "outputs": ["main"],
        "fields": [_f("minutes", "Пауза, минут", "number", default=60, min=1, max=43200)],
    },
    "logic.set": {
        "group": "logic", "ico": "🧮", "label": "Переменная",
        "desc": "Запомнить значение: дальше оно доступно как {{vars.имя}}.",
        "outputs": ["main"],
        "fields": [_f("name", "Имя (латиница, цифры, _)", default="x"),
                   _f("value", "Значение", default="")],
    },
    "act.notify": {
        "group": "action", "ico": "🔔", "label": "Уведомить меня",
        "desc": "Сообщение вам в бот Infragram и в ленту уведомлений.",
        "outputs": ["main"],
        "fields": [_f("text", "Текст", "textarea", default="Новое событие: {{event_type}}")],
    },
    "act.message": {
        "group": "action", "ico": "💬", "label": "Сообщение через бота",
        "desc": "Написать клиенту, в группу или в канал от вашего бота.",
        "outputs": ["main"],
        "fields": [
            _f("bot_id", "Бот (пусто — бот события)", "bot", optional=True),
            _f("chat", "Кому: {{chat_id}} клиента, @канал или -100…", default="{{chat_id}}"),
            _f("text", "Текст", "textarea", default="Спасибо! Мы скоро свяжемся с вами."),
        ],
    },
    "act.tag": {
        "group": "action", "ico": "🏷", "label": "Тег клиенту",
        "desc": "Поставить или снять тег у человека из события.",
        "outputs": ["main"],
        "fields": [
            _f("mode", "Действие", "select", default="add",
               options=[["add", "Поставить тег"], ["remove", "Снять тег"]]),
            _f("tag", "Тег", default="клиент"),
        ],
    },
    "act.deal": {
        "group": "action", "ico": "💼", "label": "Новая сделка в CRM",
        "desc": "Создаёт сделку; её номер дальше доступен как {{deal_id}}.",
        "outputs": ["main"],
        "fields": [
            _f("title", "Название", default="Заявка: {{event.title}}"),
            _f("stage", "Этап", "select", default="lead",
               options=[[k, v] for k, v in DEAL_STAGES.items()]),
            _f("amount", "Сумма (необязательно)", optional=True),
        ],
    },
    "act.deal_stage": {
        "group": "action", "ico": "📈", "label": "Этап сделки",
        "desc": "Перевести сделку на другой этап.",
        "outputs": ["main"],
        "fields": [
            _f("deal", "Номер сделки", default="{{deal_id}}"),
            _f("stage", "Новый этап", "select", default="won",
               options=[[k, v] for k, v in DEAL_STAGES.items()]),
        ],
    },
    "act.scenario": {
        "group": "action", "ico": "🔄", "label": "Запустить сценарий",
        "desc": "Повести человека из события по сценарию бота.",
        "outputs": ["main"],
        "fields": [_f("workflow_id", "Сценарий", "workflow")],
    },
    # Массовые узлы идут общей дверью шины операций (тариф, окно двойного
    # нажатия, предохранитель бана) и не чаще раза в MASS_MIN_INTERVAL_MIN
    # на узел: цепочка «каждые 5 минут → инвайт» иначе жгла бы аккаунты.
    "act.broadcast": {
        "group": "action", "ico": "📣", "label": "Рассылка подписчикам бота",
        "desc": "Массовая рассылка всем подписчикам бота или их части. "
                "Не чаще раза в час на узел.",
        "outputs": ["main"],
        "fields": [
            _f("bot_id", "Бот", "bot"),
            _f("segment", "Кому", "select", default="all",
               options=[["all", "Всем подписчикам"], ["active_7d", "Активным за 7 дней"],
                        ["active_30d", "Активным за 30 дней"],
                        ["inactive_14d", "Спящим больше 14 дней"]]),
            _f("text", "Текст", "textarea", default=""),
        ],
    },
    "act.repeat_op": {
        "group": "action", "ico": "🔁", "label": "Повторить операцию",
        "desc": "Заново запустить вашу прошлую операцию с теми же настройками: "
                "парсер, инвайт, публикацию, прогрев и другие. Не чаще раза в час на узел.",
        "outputs": ["main"],
        "fields": [_f("op_id", "Операция", "operation")],
    },
    "act.http": {
        "group": "action", "ico": "🌐", "label": "HTTP-запрос",
        "desc": "Внешняя передача приостановлена до подтверждённого контура приватности. Настройки узла сохранены.",
        "outputs": ["main"],
        "fields": [
            _f("method", "Метод", "select", default="POST",
               options=[["POST", "POST"], ["GET", "GET"]]),
            _f("url", "Адрес (https://…)", default="https://"),
            _f("body", "Тело (JSON или текст)", "textarea", optional=True,
               default='{"event": "{{event_type}}", "chat_id": "{{chat_id}}"}',
               hide_if=["method", "GET"]),
        ],
    },
}

TRIGGER_TYPES = frozenset(k for k, v in NODE_TYPES.items() if v["group"] == "trigger")

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_TPL_RE = re.compile(r"\{\{\s*([^{}\s]{1,80})\s*\}\}")


def outputs_of(node_type: str) -> list[str]:
    """Выходы узла: свои + «error» у всех, кроме запусков. ЧИСТАЯ."""
    spec = NODE_TYPES.get(node_type) or {}
    outs = list(spec.get("outputs") or [])
    if node_type not in TRIGGER_TYPES:
        outs.append("error")
    return outs


def catalog() -> dict:
    """Каталог для мини-аппа: узлы по группам, события, этапы. ЧИСТАЯ."""
    return {
        "groups": [{"key": k, "title": v} for k, v in GROUPS.items()],
        "nodes": [{"type": k, **{kk: vv for kk, vv in v.items()}, "outputs": outputs_of(k)}
                  for k, v in NODE_TYPES.items()],
        "out_labels": {"main": "", "yes": "да", "no": "нет", "error": "ошибка"},
        "max_nodes": MAX_NODES,
    }


def _clip_text(v, limit: int = MAX_TEXT) -> str:
    return str(v if v is not None else "").replace("\x00", "")[:limit]


def _num(v, lo: int, hi: int, default: int) -> int:
    try:
        n = int(float(str(v).strip()))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _clean_params(node_type: str, raw) -> dict:
    """Параметры узла по его полям: лишнее отбрасывается, текст обрезается,
    числа приводятся к пределам. Ошибки смысла — в problems(). ЧИСТАЯ."""
    raw = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    for f in NODE_TYPES[node_type]["fields"]:
        k, kind = f["key"], f["kind"]
        v = raw.get(k, f.get("default"))
        if kind == "number":
            out[k] = _num(v, int(f.get("min", 0)), int(f.get("max", 10 ** 6)),
                          int(f.get("default") or f.get("min", 0)))
        elif kind == "select":
            allowed = [o[0] for o in f["options"]]
            out[k] = v if v in allowed else f.get("default", allowed[0])
        elif kind == "optype":
            out[k] = v if isinstance(v, str) and _OPTYPE_RE.match(v) else ""
        elif kind in ("bot", "workflow", "operation"):
            try:
                out[k] = int(v) if v not in (None, "", 0, "0") else None
            except (TypeError, ValueError):
                out[k] = None
        else:
            out[k] = _clip_text(v)
    return out


def validate_graph(raw) -> dict:
    """Нормализовать схему из мини-аппа. ValueError — по-русски. ЧИСТАЯ.

    Черновик может быть неполным (узел без адреса, цепочка без запуска):
    сохранять его можно, включить — нет (problems)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("Схема цепочки повреждена") from None
    if not isinstance(raw, dict):
        raise ValueError("Схема цепочки повреждена")
    nodes_in = raw.get("nodes") or []
    edges_in = raw.get("edges") or []
    if not isinstance(nodes_in, list) or not isinstance(edges_in, list):
        raise ValueError("Схема цепочки повреждена")
    if len(nodes_in) > MAX_NODES:
        raise ValueError(f"В цепочке не больше {MAX_NODES} узлов")
    nodes: list[dict] = []
    types: dict[str, str] = {}
    for n in nodes_in:
        if not isinstance(n, dict):
            raise ValueError("Узел схемы повреждён")
        nid, ntype = str(n.get("id") or ""), str(n.get("type") or "")
        if not _ID_RE.match(nid):
            raise ValueError("У узла неверный номер")
        if nid in types:
            raise ValueError("Два узла с одним номером")
        if ntype not in NODE_TYPES:
            raise ValueError("Такого модуля нет в конструкторе")
        types[nid] = ntype
        nodes.append({
            "id": nid, "type": ntype,
            "name": _clip_text(n.get("name"), 60),
            "x": _num(n.get("x"), -5000, 5000, 0),
            "y": _num(n.get("y"), -5000, 5000, 0),
            "params": _clean_params(ntype, n.get("params")),
        })
    if len(edges_in) > MAX_EDGES:
        raise ValueError(f"В цепочке не больше {MAX_EDGES} связей")
    edges: list[dict] = []
    seen = set()
    for e in edges_in:
        if not isinstance(e, dict):
            raise ValueError("Связь схемы повреждена")
        src, dst = str(e.get("from") or ""), str(e.get("to") or "")
        out = str(e.get("out") or "main")
        if src not in types or dst not in types:
            raise ValueError("Связь ведёт к узлу, которого нет")
        if out not in outputs_of(types[src]):
            raise ValueError("У узла нет такого выхода")
        if types[dst] in TRIGGER_TYPES:
            raise ValueError("В узел запуска связь вести нельзя: он начинает цепочку")
        if src == dst:
            raise ValueError("Узел нельзя связать сам с собой")
        key = (src, out, dst)
        if key in seen:
            continue
        seen.add(key)
        edges.append({"from": src, "out": out, "to": dst})
    return {"nodes": nodes, "edges": edges}


def problems(graph: dict) -> list[str]:
    """Что мешает включить цепочку — по-русски, по одному на строку. ЧИСТАЯ."""
    out: list[str] = []
    nodes = graph.get("nodes") or []
    triggers = [n for n in nodes if n["type"] in TRIGGER_TYPES]
    if not triggers:
        out.append("Нет узла запуска: добавьте «Запуск» — событие, расписание, "
                   "вебхук, завершение операции или вручную")
    linked = {e["from"] for e in graph.get("edges") or []} | {e["to"] for e in graph.get("edges") or []}
    for n in nodes:
        name = node_title(n)
        p = n.get("params") or {}
        t = n["type"]
        if t in TRIGGER_TYPES and n["id"] not in linked:
            out.append(f"«{name}»: от запуска не идёт ни одной связи")
        if t not in TRIGGER_TYPES and n["id"] not in linked:
            out.append(f"«{name}»: узел ни с чем не связан")
        if t == "trigger.schedule" and p.get("mode") == "daily" and not _HHMM_RE.match(str(p.get("at") or "")):
            out.append(f"«{name}»: время — ЧЧ:ММ, например 09:00")
        if t == "logic.set" and not _VAR_RE.match(str(p.get("name") or "")):
            out.append(f"«{name}»: имя переменной — латиница, цифры и _")
        if t == "act.notify" and not str(p.get("text") or "").strip():
            out.append(f"«{name}»: пустой текст уведомления")
        if t == "act.message":
            if not str(p.get("text") or "").strip():
                out.append(f"«{name}»: пустой текст сообщения")
            if not str(p.get("chat") or "").strip():
                out.append(f"«{name}»: не указано, кому писать")
        if t == "act.tag" and not str(p.get("tag") or "").strip():
            out.append(f"«{name}»: не указан тег")
        if t == "act.deal" and not str(p.get("title") or "").strip():
            out.append(f"«{name}»: пустое название сделки")
        if t == "act.scenario" and not p.get("workflow_id"):
            out.append(f"«{name}»: не выбран сценарий")
        if t == "act.broadcast":
            if not p.get("bot_id"):
                out.append(f"«{name}»: не выбран бот")
            if not str(p.get("text") or "").strip():
                out.append(f"«{name}»: пустой текст рассылки")
        if t == "act.repeat_op" and not p.get("op_id"):
            out.append(f"«{name}»: не выбрана операция")
        if t == "act.http" and not re.match(r"^https?://[^\s/]+", str(p.get("url") or "")):
            out.append(f"«{name}»: адрес запроса должен начинаться с https://")
    return out


def node_title(node: dict) -> str:
    spec = NODE_TYPES.get(node.get("type") or "") or {}
    return node.get("name") or spec.get("label") or "узел"


def successors(graph: dict, node_id: str, out: str) -> list[str]:
    """Куда ведёт выход узла, в порядке связей. ЧИСТАЯ."""
    return [e["to"] for e in graph.get("edges") or []
            if e["from"] == node_id and e["out"] == out]


def node_by_id(graph: dict, node_id: str) -> dict | None:
    for n in graph.get("nodes") or []:
        if n["id"] == node_id:
            return n
    return None


# ── Данные цепочки ──────────────────────────────────────────────────────────

def lookup(ctx: dict, path: str):
    """Значение по пути «a.b.c» в данных прогона. Первый кусок ищется в самих
    данных, затем в событии и в переменных: {{amount}} = {{event.amount}}.
    Нет значения — None. ЧИСТАЯ."""
    parts = [p for p in str(path or "").split(".") if p]
    if not parts:
        return None
    roots = [ctx, ctx.get("event") or {}, ctx.get("vars") or {}, ctx.get("nodes") or {}]
    for root in roots:
        cur: Any = root
        ok = True
        for p in parts:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
                cur = cur[int(p)]
            else:
                ok = False
                break
        if ok:
            return cur
    return None


def _as_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "да" if v else "нет"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)[:MAX_TEXT]
    return str(v)


def render(text: str, ctx: dict) -> str:
    """Подставить {{путь}} из данных прогона. Неизвестный путь — пусто. ЧИСТАЯ."""
    return _TPL_RE.sub(lambda m: _as_text(lookup(ctx, m.group(1))), str(text or ""))[:MAX_TEXT * 2]


def _to_float(v) -> float | None:
    try:
        return float(str(v).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return None


def outcome_statuses(outcome) -> frozenset:
    """Статусы очереди для итога узла «Операция завершилась». ЧИСТАЯ."""
    return _OUTCOME_STATUSES.get(outcome or "any", _OUTCOME_STATUSES["any"])


def operation_trigger_matches(node: dict, op_type: str, status: str) -> bool:
    """Узел «Операция завершилась» и завершённая операция. ЧИСТАЯ."""
    if node.get("type") != "trigger.operation":
        return False
    p = node.get("params") or {}
    want = p.get("op_type") or ""
    if want and want != op_type:
        return False
    return status in outcome_statuses(p.get("outcome"))


def check_condition(left: str, op: str, right: str) -> bool:
    """Условие узла «Условие». ЧИСТАЯ."""
    a, b = str(left or "").strip(), str(right or "").strip()
    if op == "filled":
        return bool(a)
    if op == "empty":
        return not a
    if op == "contains":
        return bool(b) and b.lower() in a.lower()
    if op in ("gt", "lt"):
        x, y = _to_float(a), _to_float(b)
        if x is None or y is None:
            return False
        return x > y if op == "gt" else x < y
    same = a.lower() == b.lower()
    if not same:
        x, y = _to_float(a), _to_float(b)
        same = x is not None and y is not None and x == y
    return same if op == "eq" else not same


def every_slot(epoch_seconds: float, minutes: int) -> int:
    """Номер окна «каждые N минут»: запуск — раз в окно. ЧИСТАЯ."""
    return int(epoch_seconds // 60) // max(5, int(minutes or 5))


# ── Готовые цепочки ─────────────────────────────────────────────────────────
# Начать с пустого холста трудно: шаблон показывает, как узлы связываются, и
# после правки текста уже работает.

def _n(nid, ntype, x, y, **params) -> dict:
    return {"id": nid, "type": ntype, "x": x, "y": y, "params": params}


TEMPLATES: dict[str, dict] = {
    "order": {
        "label": "Новый заказ → уведомить, тег, сделка",
        "graph": {
            "nodes": [
                _n("n1", "trigger.event", 0, 80, event="order.created"),
                _n("n2", "act.notify", 260, 0, text="🛒 Новый заказ: {{event.title}} {{event.amount}}"),
                _n("n3", "act.tag", 260, 120, mode="add", tag="покупатель"),
                _n("n4", "act.deal", 260, 240, title="Заказ {{event.title}}", stage="proposal"),
            ],
            "edges": [{"from": "n1", "out": "main", "to": "n2"},
                      {"from": "n1", "out": "main", "to": "n3"},
                      {"from": "n1", "out": "main", "to": "n4"}],
        },
    },
    "won": {
        "label": "Сделка выиграна → спасибо клиенту через день",
        "graph": {
            "nodes": [
                _n("n1", "trigger.event", 0, 80, event="deal.stage_changed"),
                _n("n2", "logic.if", 250, 80, value="{{event.stage}}", op="eq", compare="won"),
                _n("n3", "logic.delay", 500, 20, minutes=1440),
                _n("n4", "act.message", 750, 20, chat="{{chat_id}}",
                   text="Спасибо за покупку! Если что-то понадобится — пишите."),
            ],
            "edges": [{"from": "n1", "out": "main", "to": "n2"},
                      {"from": "n2", "out": "yes", "to": "n3"},
                      {"from": "n3", "out": "main", "to": "n4"}],
        },
    },
    "op_problem": {
        "label": "Операция с ошибками → уведомить с итогом",
        "graph": {
            "nodes": [
                _n("n1", "trigger.operation", 0, 80, op_type="", outcome="problem"),
                _n("n2", "act.notify", 260, 80,
                   text="⚠️ {{event.op_name}} — {{event.status_ru}}: "
                        "{{event.done}} из {{event.total}}. {{event.error}}"),
            ],
            "edges": [{"from": "n1", "out": "main", "to": "n2"}],
        },
    },
    "morning": {
        "label": "Каждое утро → запрос в свою систему → уведомить",
        "graph": {
            "nodes": [
                _n("n1", "trigger.schedule", 0, 80, mode="daily", at="09:00"),
                _n("n2", "act.http", 250, 80, method="GET", url="https://"),
                _n("n3", "act.notify", 500, 20, text="Ответ системы: {{n2.body}}"),
                _n("n4", "act.notify", 500, 160, text="Система не ответила: {{error}}"),
            ],
            "edges": [{"from": "n1", "out": "main", "to": "n2"},
                      {"from": "n2", "out": "main", "to": "n3"},
                      {"from": "n2", "out": "error", "to": "n4"}],
        },
    },
}


def template_graph(key: str) -> dict:
    """Схема шаблона, уже нормализованная; пусто — один узел «вручную». ЧИСТАЯ."""
    t = TEMPLATES.get(key or "")
    if not t:
        return validate_graph({"nodes": [_n("n1", "trigger.manual", 0, 80)], "edges": []})
    return validate_graph(t["graph"])
