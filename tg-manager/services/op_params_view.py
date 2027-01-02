"""Параметры операции — человеческим языком, для карточки операции.

ЗАЧЕМ. Карточка операции показывала статус, прогресс и итог, но не то, ЧТО
именно запускали: какой текст ушёл, в какие каналы, с каких аккаунтов, с какой
паузой. Ответ на главный вопрос после неудачи — «а с какими настройками я это
запускал?» — лежал в params операции и до экрана не доходил вообще.

КАК. Известные ключи params переводятся в строки «подпись — значение».
Списки называются числом и первыми значениями, а не вываливаются целиком.
Незнакомые и служебные ключи (отметки прогона, id исходной операции) не
показываются: строка, которую человек не может понять, хуже отсутствующей.
Секреты (токены, сессии, прокси, пароли) не показываются НИКОГДА — даже если
попали в params по ошибке.

Модуль ЧИСТЫЙ: без БД и сети, тестируется напрямую.
"""
from __future__ import annotations

from typing import Any

# Ключи, значения которых нельзя показывать ни при каких условиях.
_SECRET_PARTS = ("token", "session", "proxy", "password", "secret", "api_key", "hash")

# Служебные ключи: отметки прогона и связи между операциями — человеку не нужны.
_INTERNAL = frozenset({
    "owner_id", "source_op_id", "launched_bot_ids", "launched_bc_ids",
    "journal_op_ids", "approval_token", "channel_acc_pairs", "run_now",
    "strike_chain", "retry_of", "scheduled_for", "cloned_from_op",
})

_TARGET_RU = {"all": "каналы и группы", "channels": "только каналы", "groups": "только группы"}
_DELAY_MODE_RU = {"fast": "быстро", "normal": "обычно", "slow": "медленно",
                  "smart": "умная (по состоянию аккаунтов)", "safe": "бережно"}
_SEGMENT_RU = {"all": "все подписчики", "all_each": "все подписчики каждого бота",
               "unique": "уникальные люди", "selected_bots": "выбранные боты",
               "cluster": "кластер ботов", "active_7d": "активные за 7 дней",
               "active_30d": "активные за 30 дней", "inactive_14d": "спящие (14+ дней)",
               "cold_all": "холодные", "lost_all": "ушедшие"}

# (ключ, подпись, вид значения). Порядок — порядок строк на экране.
_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("text", "Текст", "text"),
    ("text_to_post", "Текст поста", "text"),
    ("message_text", "Текст", "text"),
    ("name", "Имя", "text"),
    ("title", "Название", "text"),
    ("description", "Описание", "text"),
    ("short_description", "Краткое описание", "text"),
    ("about", "Описание", "text"),
    ("greeting", "Приветствие", "text"),
    ("welcome", "Приветствие", "text"),
    ("value", "Новое значение", "text"),
    ("field", "Поле", "text"),
    ("source", "Источник", "text"),
    ("source_ref", "Источник", "text"),
    ("channel", "Канал", "text"),
    ("channel_ref", "Канал", "text"),
    ("niche", "Ниша", "text"),
    ("target", "Куда", "target"),
    ("segment", "Аудитория", "segment"),
    ("channel_ids", "Каналы", "list"),
    ("target_refs", "Цели", "list"),
    ("targets", "Цели", "list"),
    ("links", "Чаты", "list"),
    ("channels", "Каналы", "list"),
    ("usernames", "Получатели", "list"),
    ("user_refs", "Люди", "list"),
    ("user_ids", "Люди", "list"),
    ("phones", "Номера", "list"),
    ("bot_ids", "Боты", "list"),
    ("selected_bot_ids", "Боты", "list"),
    ("msg_ids", "Сообщения", "list"),
    ("account_ids", "Аккаунты", "account_list"),
    ("acc_id", "Аккаунт", "account"),
    ("account_id", "Аккаунт", "account"),
    ("count", "Количество", "num"),
    ("acc_count", "Аккаунтов", "num"),
    ("bot_count", "Ботов на аккаунт", "num"),
    ("limit", "Лимит", "num"),
    ("msg_count", "Сообщений", "num"),
    ("delay", "Пауза между действиями", "seconds"),
    ("delay_seconds", "Пауза между действиями", "seconds"),
    ("delay_mode", "Темп", "delay_mode"),
    ("repeat_interval_min", "Повтор", "repeat"),
    ("repeat_count", "Повторов", "num"),
    ("silent", "Без звука", "bool"),
    ("premium_only", "Только Premium", "bool"),
    ("skip_invited", "Пропускать уже приглашённых", "bool"),
    ("use_daughter_groups", "Через дочерние группы", "bool"),
    ("is_group", "Создавать группы", "bool"),
    ("all", "Все", "bool"),
    ("buttons", "Кнопки", "buttons"),
    ("pillar", "Рубрика", "text"),
)

_LIST_PREVIEW = 3
_TEXT_MAX = 300


def _secret(key: str) -> bool:
    k = key.lower()
    return any(p in k for p in _SECRET_PARTS)


def _short(v: Any, n: int = _TEXT_MAX) -> str:
    s = " ".join(str(v).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _as_int(x: Any) -> int | None:
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _fmt(kind: str, v: Any, account_names: dict | None = None) -> str | None:
    if v is None or v == "" or v == [] or v == {}:
        return None
    if kind == "text":
        return _short(v)
    if kind == "list":
        items = v if isinstance(v, (list, tuple)) else [v]
        items = [x for x in items if x not in (None, "")]
        if not items:
            return None
        head = ", ".join(_short(x, 40) for x in items[:_LIST_PREVIEW])
        more = len(items) - _LIST_PREVIEW
        return f"{len(items)}: {head}" + (f" и ещё {more}" if more > 0 else "")
    if kind == "account":
        # Имя вместо голого id, если его удалось резолвить (карта от хендлера).
        nm = (account_names or {}).get(_as_int(v))
        return nm or f"#{v}"
    if kind == "account_list":
        items = v if isinstance(v, (list, tuple)) else [v]
        items = [x for x in items if x not in (None, "")]
        if not items:
            return None
        names = account_names or {}
        labels = [names.get(_as_int(x)) or f"#{x}" for x in items]
        head = ", ".join(_short(x, 40) for x in labels[:_LIST_PREVIEW])
        more = len(labels) - _LIST_PREVIEW
        return f"{len(labels)}: {head}" + (f" и ещё {more}" if more > 0 else "")
    if kind == "num":
        try:
            n = int(v)
        except (TypeError, ValueError):
            return None
        return "все" if n == 0 else str(n)
    if kind == "seconds":
        try:
            s = int(v)
        except (TypeError, ValueError):
            return None
        if s < 0:
            return "без паузы"
        return f"{s} {_plural(s, 'секунда', 'секунды', 'секунд')}"
    if kind == "repeat":
        try:
            m = int(v)
        except (TypeError, ValueError):
            return None
        if m <= 0:
            return None
        if m % 1440 == 0:
            d = m // 1440
            return f"каждые {d} {_plural(d, 'день', 'дня', 'дней')}" if d > 1 else "каждый день"
        if m % 60 == 0:
            h = m // 60
            return f"каждые {h} {_plural(h, 'час', 'часа', 'часов')}" if h > 1 else "каждый час"
        return f"каждые {m} мин"
    if kind == "bool":
        return "да" if v is True or str(v).lower() in ("1", "true", "yes") else None
    if kind == "target":
        return _TARGET_RU.get(str(v), None)
    if kind == "segment":
        return _SEGMENT_RU.get(str(v), None)
    if kind == "delay_mode":
        return _DELAY_MODE_RU.get(str(v), None)
    if kind == "buttons":
        if not isinstance(v, list):
            return None
        names = [_short((b or {}).get("text") or "", 30) for b in v if isinstance(b, dict)]
        names = [x for x in names if x]
        return f"{len(names)}: " + ", ".join(names[:_LIST_PREVIEW]) if names else None
    return None


def describe(op_type: str | None, params: Any,
             account_names: dict | None = None) -> list[dict]:
    """[{label, value}] для экрана. Пустой список — показывать нечего.

    account_names: карта id аккаунта → читаемое имя (first_name/@username/телефон).
    Передаётся хендлером (у него есть БД); без неё аккаунты показываются как #id —
    прежнее поведение, но владелец видел номера вместо имён.
    """
    if not isinstance(params, dict):
        return []
    out: list[dict] = []
    seen_labels: set[str] = set()
    project_id = params.get("project_id")
    if project_id is None and op_type == "deploy_network":
        project_id = params.get("instance_id")
    if type(project_id) is int and project_id > 0:
        out.append({"label": "Проект", "value": f"#{project_id}"})
    for key, label, kind in _FIELDS:
        if key not in params or key in _INTERNAL or _secret(key):
            continue
        if op_type == "strike" and key == "account_ids":
            label = "Выбрано при запуске"
        val = _fmt(kind, params.get(key), account_names)
        if val is None:
            continue
        if label in seen_labels:      # «Текст» и «Описание» из двух ключей — один раз
            continue
        seen_labels.add(label)
        out.append({"label": label, "value": val})
    return out


# ── «Повторить с правками» ─────────────────────────────────────────────────
#
# Карточка операции умела «Повторить» — доделать остаток той же работы. Но
# самое частое желание после прогона другое: запустить ТО ЖЕ САМОЕ ещё раз,
# поправив текст, паузу или количество. Раньше для этого надо было найти экран
# запуска и заново выбрать каналы, аккаунты и всё остальное.
#
# Править можно только то, что человек понимает и может проверить глазами:
# текст, числа, паузы, флажки. Списки целей (каналы, аккаунты, люди) копируются
# как есть — их меняют на экране запуска, где есть выбор и проверка.

EDITABLE_KINDS = frozenset({"text", "num", "seconds", "bool"})

# Отметки ПРОГОНА, которые исполнитель дописывает в params по ходу работы. В
# копию они не переходят: по ним исполнитель решил бы, что работа уже сделана
# (launched_bot_ids — «рассылки по этим ботам заведены», broadcast_id — «эта
# рассылка уже идёт», retry_of_op — «смотри журнал предка, там всё отмечено»),
# и копия не сделала бы ничего. Расписание тоже не копируется: копия — один
# запуск, а не вторая цепочка.
CLONE_DROP = frozenset({
    "retry_of_op", "journal_op_ids", "launched_bot_ids", "launched_bc_ids",
    "broadcast_id", "recurring_next_op", "approval_token",
    "repeat_interval_min", "repeat_count", "cloned_from_op", "from_template",
})

_TEXT_LIMIT = 4096
_NUM_MAX = 1_000_000
_SECONDS_MAX = 86_400


def editable(op_type: str | None, params: Any) -> list[dict]:
    """Поля, которые можно поправить перед копией: [{key,label,kind,value}]."""
    if not isinstance(params, dict):
        return []
    out: list[dict] = []
    for key, label, kind in _FIELDS:
        if kind not in EDITABLE_KINDS or key not in params:
            continue
        if key in _INTERNAL or key in CLONE_DROP or _secret(key):
            continue
        v = params.get(key)
        if kind == "text":
            if not isinstance(v, str):
                continue
        elif kind in ("num", "seconds"):
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
        else:
            v = v is True or str(v).lower() in ("1", "true", "yes")
        out.append({"key": key, "label": label, "kind": kind, "value": v})
    return out


# Списки целей, которые копия операции может взять заново из общего выбора
# (services/target_sets.py): «повторить на другой экосистеме» (ТЗ 05:
# duplicate to another ecosystem / apply to other targets).
RETARGET_FIELDS = (("channel_ids", "channel"), ("account_ids", "account"))
RETARGET_GROWTH_FLOOR = 100


async def owned_retarget_ids(pool, owner_id: int, field: str, raw) -> list[int]:
    """Новые цели копии или шаблона — только id владельца, только список чисел.

    Мини-апп шлёт общий выбор (*_select), и middleware уже сверяет его с
    владельцем. Но сырой channel_ids/account_ids в теле запроса шёл в params
    как есть: строка или словарь проходили проверку длины, чужие id — тоже
    (#1324, разбор прода 02.01.2027). TargetSelectError — ValueError с текстом
    для человека."""
    from services import target_sets
    return await target_sets.resolve(pool, owner_id, {"kind": dict(RETARGET_FIELDS)[field],
                                                      "ids": raw})


def retarget_field(params: Any) -> tuple[str, str] | None:
    """(поле, вид целей), если цели операции — список id, иначе None."""
    if not isinstance(params, dict):
        return None
    for field, kind in RETARGET_FIELDS:
        val = params.get(field)
        if isinstance(val, list) and val:
            return field, kind
    return None


def clone_params(op_type: str | None, params: Any, changes: Any) -> dict:
    """params копии: исходные минус отметки прогона, плюс проверенные правки.

    ValueError с русским текстом — правка не принята (чужой ключ, пустой
    текст, число вне границ). Исходный словарь не меняется.
    """
    base = dict(params) if isinstance(params, dict) else {}
    allowed = {f["key"]: f for f in editable(op_type, base)}
    if changes is None:
        changes = {}
    if not isinstance(changes, dict):
        raise ValueError("Правки не разобраны")
    out = {k: v for k, v in base.items()
           if k not in CLONE_DROP and not str(k).startswith("_")}
    for key, val in changes.items():
        f = allowed.get(key)
        if f is None:
            raise ValueError("Это поле у операции не правится")
        kind, label = f["kind"], f["label"]
        if kind == "text":
            text = str(val if val is not None else "").strip()
            if not text:
                raise ValueError(f"«{label}»: не может быть пустым")
            if len(text) > _TEXT_LIMIT:
                raise ValueError(f"«{label}»: длиннее {_TEXT_LIMIT} знаков")
            out[key] = text
        elif kind in ("num", "seconds"):
            try:
                n = int(val)
            except (TypeError, ValueError):
                raise ValueError(f"«{label}»: нужно целое число") from None
            top = _SECONDS_MAX if kind == "seconds" else _NUM_MAX
            if n < 0 or n > top:
                raise ValueError(f"«{label}»: от 0 до {top}")
            out[key] = n
        else:
            out[key] = bool(val is True or str(val).lower() in ("1", "true", "yes"))
    return out


# ── Параметры DM-кампании ──────────────────────────────────────────────────
#
# Операция рассылки в ЛС несёт в params только campaign_id: текст, аудитория,
# лимиты и отправители живут в строке dm_campaigns. Поэтому карточка такой
# операции показывала «Параметров для показа нет», хотя владелец запускал
# вполне определённый текст по определённому списку. Хендлер читает строку
# кампании (со скоупом владельца) и отдаёт её сюда.

_DM_TARGET_RU = {
    "all_bots": "все подписчики ботов", "bot_users": "подписчики бота",
    "cohort": "когорта по активности", "contacts": "все контакты",
    "segment": "сегмент контактов", "parsed_audience": "аудитория парсера",
    "import_list": "свой список", "crm": "CRM-контакты (устар.)",
}
_DM_PACE_RU = {"slow": "медленно", "normal": "обычно", "fast": "быстро",
               "max": "максимально быстро", "auto": "автоматически по состоянию флота"}
_DM_COHORT_RU = {"hot": "горячие (активны за сутки)", "warm": "тёплые (за неделю)",
                 "cold": "холодные (за месяц)", "lost": "ушедшие (больше месяца)"}
_DM_GENDER_RU = {"m": "мужчины", "f": "женщины"}


def _dm_recipient(item: Any) -> str | None:
    if isinstance(item, dict):
        uname = str(item.get("username") or "").strip().lstrip("@")
        if uname:
            return "@" + uname
        uid = _as_int(item.get("user_id"))
        return str(uid) if uid and uid > 0 else None
    s = str(item or "").strip()
    return s or None


def describe_dm_campaign(campaign: Any, account_names: dict | None = None,
                         daily_cap_default: int | None = None) -> list[dict]:
    """[{label, value}] параметров DM-кампании для карточки её операции.

    campaign — строка dm_campaigns (name, text_template, target_type,
    total_targets, params). Секреты и служебные отметки не показываются.
    """
    if not isinstance(campaign, dict):
        return []
    params = campaign.get("params") or {}
    if isinstance(params, str):
        import json as _json
        try:
            params = _json.loads(params)
        except (TypeError, ValueError):
            params = {}
    if not isinstance(params, dict):
        params = {}
    out: list[dict] = []

    def add(label: str, value: str | None) -> None:
        if value:
            out.append({"label": label, "value": value})

    add("Кампания", _short(campaign.get("name") or "", 80) or None)
    add("Текст", _fmt("text", campaign.get("text_template")))
    if params.get("media_url"):
        add("Медиа", "приложено к сообщению")
    ttype = str(campaign.get("target_type") or "")
    add("Аудитория", _DM_TARGET_RU.get(ttype) or (ttype or None))
    if ttype == "cohort":
        add("Когорта", _DM_COHORT_RU.get(str(params.get("cohort_type") or "warm")))
    if params.get("gender_filter") in _DM_GENDER_RU:
        add("Пол", _DM_GENDER_RU[params["gender_filter"]])
    items = params.get("import_list")
    if ttype == "import_list" and isinstance(items, list):
        add("Список", _fmt("list", [x for x in map(_dm_recipient, items) if x]))
    total = _as_int(campaign.get("total_targets"))
    if total and total > 0:
        add("Получателей", str(total))
    cap = _as_int(params.get("per_account_daily"))
    if cap and cap > 0:
        add("Лимит ЛС в день на аккаунт", str(cap))
    else:
        add("Лимит ЛС в день на аккаунт",
            "подбирается системой для каждого аккаунта"
            + (f", новым — не больше {daily_cap_default}" if daily_cap_default else ""))
    add("Темп", _DM_PACE_RU.get(str(params.get("pace") or "normal")))
    add("Ночью", "не пишем (по часовому поясу прокси аккаунта)"
        if params.get("quiet_hours", True) is not False else "пишем и ночью")
    add("Имя, если неизвестно", _fmt("text", params.get("name_fallback")))
    acc = _fmt("account_list", params.get("account_ids"), account_names)
    add("Отправители", acc or "весь живой флот")
    return out


# ── Операции, которые хранят только ссылку на свой объект ──────────────────
#
# Прогрев в чате, активность в своих ресурсах, сетка контента, скан ниши и
# передача подарков ставятся с params вида {"session_id": 7}: всё, что
# владелец настроил, живёт в строке сессии, сетки, кампании или плана.
# Карточка такой операции писала «Параметров для показа нет». Хендлер читает
# строку объекта (только перечисленные колонки, со скоупом владельца) и
# отдаёт её сюда. Платёжные поля плана подарков сюда не входят никогда.

# op_type → (ключ params со ссылкой, таблица, ((колонка, подпись, вид), ...))
REF_VIEWS: dict[str, tuple[str, str, tuple[tuple[str, str, str], ...]]] = {
    "chat_warmup": ("session_id", "chat_warmup_sessions", (
        ("chat_ref", "Чат", "text"),
        ("mode", "Режим", "text"),
        ("intensity", "Интенсивность", "text"),
        ("account_ids", "Аккаунты", "account_list"),
        ("messages_sent", "Сообщений за всё время", "count"),
    )),
    "resource_activity": ("session_id", "resource_activity_sessions", (
        ("name", "Название", "text"),
        ("resource_refs", "Ресурсы", "list"),
        ("account_ids", "Аккаунты", "account_list"),
        ("current_day", "Пройдено дней", "count"),
        ("target_days", "Всего дней", "count"),
        ("daily_actions", "Действий в день", "count"),
    )),
    "content_mesh": ("mesh_id", "content_meshes", (
        ("name", "Название", "text"),
        ("source_channel", "Канал-источник", "text"),
        ("source_account_id", "Аккаунт", "account"),
        ("delay_minutes", "Задержка, мин", "count"),
        ("append_text", "Добавляемый текст", "text"),
    )),
    "niche_scan": ("campaign_id", "niche_campaigns", (
        ("title", "Название", "text"),
        ("niche", "Ниша", "text"),
        ("geo", "Гео", "text"),
        ("keywords", "Ключевые слова", "list"),
        ("min_members", "Минимум участников", "count"),
    )),
    "gift_transfer": ("plan_id", "gift_transfer_plans", (
        ("name", "План", "text"),
        ("recipient_username", "Получатель", "username"),
        ("recipient_name", "Имя получателя", "text"),
        ("total_gifts", "Подарков", "count"),
    )),
}


def ref_lookup(op_type: str | None, params: Any) -> tuple[str, str, tuple[str, ...], int] | None:
    """(таблица, колонки, ...) для чтения объекта операции, или None.

    Возвращает (table, columns, id): хендлер читает
    `SELECT <columns> FROM <table> WHERE id=$1 AND owner_id=$2`. Таблицы и
    колонки — только из REF_VIEWS, не из params.
    """
    spec = REF_VIEWS.get(str(op_type or ""))
    if not spec or not isinstance(params, dict):
        return None
    key, table, fields = spec
    ref = _as_int(params.get(key))
    if not ref or ref <= 0:
        return None
    return table, tuple(f[0] for f in fields), ref


def ref_account_ids(op_type: str | None, row: Any) -> set[int]:
    """id аккаунтов из строки объекта — чтобы показать имена, а не номера."""
    spec = REF_VIEWS.get(str(op_type or ""))
    out: set[int] = set()
    if not spec or not isinstance(row, dict):
        return out
    for col, _label, kind in spec[2]:
        v = row.get(col)
        vals = v if isinstance(v, (list, tuple)) else [v]
        if kind in ("account", "account_list"):
            for x in vals:
                i = _as_int(x)
                if i and i > 0:
                    out.add(i)
    return out


def describe_ref(op_type: str | None, row: Any,
                 account_names: dict | None = None) -> list[dict]:
    """[{label, value}] из строки объекта операции. Пусто — показывать нечего."""
    spec = REF_VIEWS.get(str(op_type or ""))
    if not spec or not isinstance(row, dict):
        return []
    out: list[dict] = []
    for col, label, kind in spec[2]:
        v = row.get(col)
        if kind == "count":
            n = _as_int(v)
            val = str(n) if n is not None and n >= 0 else None
        elif kind == "username":
            u = str(v or "").strip().lstrip("@")
            val = ("@" + u) if u else None
        else:
            val = _fmt(kind, v, account_names)
        if val:
            out.append({"label": label, "value": val})
    return out
