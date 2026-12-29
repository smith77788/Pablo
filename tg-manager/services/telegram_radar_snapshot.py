"""Telegram Behavior Radar — обезличенный снимок сдвигов в поведении Telegram.

ЗАЧЕМ. Флот каждый день получает от Telegram ответы на свои действия: пропуск,
защитную паузу (FloodWait), ограничение (PeerFlood, запрет писать), санкцию на
аккаунт (спам-блок, заморозка), сбой на стороне серверов мессенджера. Сводка
радара рассказывает читателям канала сообщества, как сейчас ведёт себя САМ
Telegram: где он стал строже или мягче по сравнению со своей нормой за месяц,
какие темп, прогрев и часы он сейчас воспринимает как естественные.

Этот модуль — контракт между слоями: агрегатор (telegram_radar_aggregator)
строит снимок, редактор (telegram_radar_editor) пишет по нему текст, рабочий
цикл (telegram_radar) хранит его рядом с постом. Модели строгие
(`extra="forbid"`, ограниченные числа, подписи только из словарей ниже), а
`assert_zero_pii` повторно проходит готовый JSON: в снимке не может оказаться
id, номера, токена, юзернейма или текста сообщения, даже если в агрегатор
когда-нибудь попадёт лишняя колонка.

Внутренние метрики Infragram (сколько задач, сколько аккаунтов, нагрузка
серверов) в снимок НЕ входят: объёмы нужны агрегатору только для порогов
достоверности и в модель не передаются.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = 1

WindowKind = Literal["24h", "7d"]
Direction = Literal["stricter", "softer", "stable"]

# ── Категории действий ───────────────────────────────────────────────────────
# Один словарь и для типа операции (operation_queue.op_type), и для метки
# действия журнала пауз (account_flood_log.action_type): у них разный словарь
# имён, а читателю нужна одна понятная категория.
CATEGORY_LABELS: dict[str, str] = {
    "messages": "сообщения и публикации",
    "joins": "вступления и подписки",
    "invites": "приглашения в каналы и чаты",
    "contacts": "работа с контактами",
    "search": "поиск и проверки",
    "setup": "создание и настройка каналов и чатов",
    "profile": "активность и прогрев профиля",
}
Category = Literal["messages", "joins", "invites", "contacts", "search", "setup", "profile"]

# Точные имена, которые ключевые слова разобрали бы неверно.
_EXACT_CATEGORY: dict[str, str] = {
    "chat_warmup": "messages",       # прогрев в чатах — это реплики в чатах
    "mesh_send": "messages",
    "mesh_poll": "search",
    "business_bot": "messages",
    "promote": "setup",              # выдача прав администратора
    "keep_online": "profile",
    "console": "profile",
    "story": "profile",
}
# Порядок важен: первое совпадение решает («invite_to_channel» — приглашение,
# а не настройка канала).
_KEYWORD_CATEGORY: tuple[tuple[str, str], ...] = (
    ("invite", "invites"),
    ("join", "joins"), ("leave", "joins"), ("subscrib", "joins"), ("boost", "joins"),
    ("follow", "joins"),
    ("contact", "contacts"),
    ("dm", "messages"), ("message", "messages"), ("broadcast", "messages"),
    ("publish", "messages"), ("post", "messages"), ("send", "messages"),
    ("reply", "messages"), ("comment", "messages"), ("react", "messages"),
    ("forward", "messages"), ("sales", "messages"),
    ("search", "search"), ("parse", "search"), ("scan", "search"), ("check", "search"),
    ("probe", "search"), ("resolve", "search"), ("analy", "search"), ("rank", "search"),
    ("channel", "setup"), ("chat", "setup"), ("group", "setup"), ("create", "setup"),
    ("edit", "setup"), ("rename", "setup"), ("avatar", "setup"), ("admin", "setup"),
    ("warmup", "profile"), ("warm", "profile"), ("activity", "profile"),
    ("ghost", "profile"), ("profile", "profile"), ("online", "profile"),
)


def action_category(name: Optional[str]) -> Optional[str]:
    """Категория действия по имени операции или метке паузы; None — не относим
    никуда (стратегия удара, служебные метки), такие строки в снимок не идут."""
    key = (name or "").strip().lower()
    if not key or key == "default":
        return None
    if key in _EXACT_CATEGORY:
        return _EXACT_CATEGORY[key]
    for needle, cat in _KEYWORD_CATEGORY:
        if needle in key:
            return cat
    return None


# ── Профили аккаунтов ────────────────────────────────────────────────────────
SEGMENT_LABELS: dict[str, dict[str, str]] = {
    "account_age": {
        "fresh": "свежие аккаунты (до месяца)",
        "young": "аккаунты от 1 до 6 месяцев",
        "mature": "аккаунты от полугода до года",
        "aged": "аккаунты старше года",
    },
    "warmup": {
        "none": "аккаунты без прогрева",
        "light": "аккаунты с лёгким прогревом",
        "deep": "аккаунты с плавным глубоким прогревом",
    },
    "phone_region": {
        "RU": "номера России", "UA": "номера Украины", "BY": "номера Беларуси",
        "KZ": "номера Казахстана", "UZ": "номера Узбекистана", "KG": "номера Киргизии",
        "AM": "номера Армении", "GE": "номера Грузии", "AZ": "номера Азербайджана",
        "MD": "номера Молдовы", "TJ": "номера Таджикистана",
        "US": "номера США и Канады", "GB": "номера Великобритании", "DE": "номера Германии",
        "FR": "номера Франции", "IT": "номера Италии", "ES": "номера Испании",
        "PL": "номера Польши", "NL": "номера Нидерландов", "TR": "номера Турции",
        "IN": "номера Индии", "ID": "номера Индонезии", "PH": "номера Филиппин",
        "VN": "номера Вьетнама", "TH": "номера Таиланда", "MY": "номера Малайзии",
        "BR": "номера Бразилии", "MX": "номера Мексики", "AR": "номера Аргентины",
        "CO": "номера Колумбии", "NG": "номера Нигерии", "EG": "номера Египта",
        "IL": "номера Израиля", "AE": "номера ОАЭ", "PK": "номера Пакистана",
        "BD": "номера Бангладеш", "CN": "номера Китая", "HK": "номера Гонконга",
    },
}
Dimension = Literal["account_age", "warmup", "phone_region"]

# Окно «естественного темпа»: интервал от предыдущего действия того же аккаунта.
PACE_BOUNDS_S: tuple[int, ...] = (0, 10, 30, 60, 180, 600, 3600)


# ── Модели ────────────────────────────────────────────────────────────────────
_STRICT = ConfigDict(extra="forbid", frozen=True)
Pct = Field(ge=0, le=100)
DeltaPp = Field(ge=-100, le=100)
Seconds = Field(ge=0, le=7 * 86400)


class RadarWindow(BaseModel):
    """Текущее окно и норма. Норма — остаток последних 30 дней до начала окна:
    журналы паузы и операций хранятся 30 дней (services/db_maintenance), и
    более длинная база была бы неполной без предупреждения."""
    model_config = _STRICT
    kind: WindowKind
    current_start: datetime
    current_end: datetime
    baseline_start: datetime
    baseline_end: datetime
    baseline_days: int = Field(ge=1, le=30)
    timezone_label: Literal["МСК"] = "МСК"


class ShareShift(BaseModel):
    """Доля действий, на которые Telegram ответил паузой или ограничением,
    в окне и в норме, и вывод о сдвиге (значимый — по z-критерию доли)."""
    model_config = _STRICT
    current_pct: float = Pct
    baseline_pct: Optional[float] = Field(default=None, ge=0, le=100)
    delta_pp: Optional[float] = Field(default=None, ge=-100, le=100)
    direction: Direction = "stable"


class PauseShift(BaseModel):
    """Средняя длительность защитной паузы Telegram, секунды."""
    model_config = _STRICT
    current_avg_s: int = Seconds
    baseline_avg_s: Optional[int] = Field(default=None, ge=0, le=7 * 86400)
    change_pct: Optional[float] = Field(default=None, ge=-100, le=10000)
    long_share_pct: float = Pct          # паузы длиннее 5 минут
    direction: Direction = "stable"


class ActionShift(BaseModel):
    model_config = _STRICT
    category: Category
    label: str
    restraint: ShareShift
    pause: Optional[PauseShift] = None

    @model_validator(mode="after")
    def _label_from_dictionary(self):
        if self.label != CATEGORY_LABELS[self.category]:
            raise ValueError("подпись категории не из словаря")
        return self


class PaceComfort(BaseModel):
    """Порог естественного темпа: самый короткий интервал между действиями, с
    которого Telegram почти не включает паузы и ограничения (≤ порога доли)."""
    model_config = _STRICT
    current_gap_s: Optional[int] = Field(default=None, ge=0, le=3600)
    baseline_gap_s: Optional[int] = Field(default=None, ge=0, le=3600)
    current_pass_pct: Optional[float] = Field(default=None, ge=0, le=100)
    rushed_restraint_pct: Optional[float] = Field(default=None, ge=0, le=100)
    rushed_below_s: Optional[int] = Field(default=None, ge=0, le=3600)
    direction: Direction = "stable"


class SegmentShift(BaseModel):
    model_config = _STRICT
    dimension: Dimension
    key: str = Field(pattern=r"^[a-zA-Z_]{2,8}$")
    label: str
    restraint: ShareShift
    sanctions_per_1000: Optional[float] = Field(default=None, ge=0, le=1000)
    sanctions_per_1000_baseline: Optional[float] = Field(default=None, ge=0, le=1000)

    @model_validator(mode="after")
    def _label_from_dictionary(self):
        if SEGMENT_LABELS[self.dimension].get(self.key) != self.label:
            raise ValueError("подпись профиля не из словаря")
        return self


class ProfileContrast(BaseModel):
    """Насколько чаще Telegram притормаживает свежие аккаунты, чем старые."""
    model_config = _STRICT
    fresh_vs_aged_pct: float = Field(ge=-100, le=10000)
    baseline_fresh_vs_aged_pct: Optional[float] = Field(default=None, ge=-100, le=10000)
    no_warmup_vs_deep_pct: Optional[float] = Field(default=None, ge=-100, le=10000)


class HourWindow(BaseModel):
    model_config = _STRICT
    start_hour: int = Field(ge=0, le=23)
    end_hour: int = Field(ge=0, le=23)      # конец не включительно, по кругу
    restraint_pct: float = Pct


class LoyaltyWindows(BaseModel):
    model_config = _STRICT
    softest: HourWindow
    strictest: HourWindow
    baseline_softest: Optional[HourWindow] = None


class TelegramAnomalies(BaseModel):
    """Сбои на стороне самого Telegram: внутренние ошибки и таймауты его
    серверов, на которые он отвечал вместо результата."""
    model_config = _STRICT
    server_failure_pct: float = Pct
    baseline_server_failure_pct: Optional[float] = Field(default=None, ge=0, le=100)
    spike: bool = False
    spike_hours: list[int] = Field(default_factory=list, max_length=24)


class Coverage(BaseModel):
    model_config = _STRICT
    enough_data: bool
    missing: list[Literal["actions", "pace", "profiles", "hours", "anomalies", "baseline"]] = (
        Field(default_factory=list))


class TelegramBehaviorShiftSnapshot(BaseModel):
    model_config = _STRICT
    schema_version: Literal[1] = SCHEMA_VERSION
    window: RadarWindow
    overall: ShareShift
    overall_pause: Optional[PauseShift] = None
    actions: list[ActionShift] = Field(default_factory=list, max_length=len(CATEGORY_LABELS))
    pace: Optional[PaceComfort] = None
    segments: list[SegmentShift] = Field(default_factory=list, max_length=64)
    profile_contrast: Optional[ProfileContrast] = None
    loyalty: Optional[LoyaltyWindows] = None
    anomalies: Optional[TelegramAnomalies] = None
    coverage: Coverage

    def to_json(self) -> str:
        text = self.model_dump_json()
        assert_zero_pii(self.model_dump(mode="json"))
        return text


# ── Zero-PII ─────────────────────────────────────────────────────────────────
class PiiLeak(ValueError):
    """В снимок попало то, что может указать на человека или аккаунт."""


# Пять и больше цифр подряд — номер, id, код; @ и ссылки — юзернеймы; строка
# вида «123:AA…» — токен бота. Даты сериализуются ISO-строкой — их и только их
# пропускаем по точному шаблону.
_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?$")
_PII_PATTERNS = (
    re.compile(r"\d{5,}"),
    re.compile(r"@\w"),
    re.compile(r"t\.me|telegram\.me|https?://", re.I),
    re.compile(r"\d+:[A-Za-z0-9_-]{20,}"),
    re.compile(r"\+\d"),
)
MAX_NUMBER = 7 * 86400          # секунды недели: любое число больше — подозрение на id


def assert_zero_pii(value, path: str = "$", *, max_len: int = 120) -> None:
    """Пройти JSON снимка и упасть на первой подозрительной строке или числе.

    `max_len` — потолок строки: в снимке только подписи из словарей (120), в
    отчёте Детектива — ещё и готовые фразы фактов (400)."""
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str) or not re.fullmatch(r"[a-z_0-9]+", k):
                raise PiiLeak(f"{path}: недопустимый ключ")
            assert_zero_pii(v, f"{path}.{k}", max_len=max_len)
        return
    if isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            assert_zero_pii(v, f"{path}[{i}]", max_len=max_len)
        return
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        if abs(value) > MAX_NUMBER:
            raise PiiLeak(f"{path}: число похоже на идентификатор")
        return
    if isinstance(value, str):
        if _ISO_DATETIME.match(value):
            return
        for pattern in _PII_PATTERNS:
            if pattern.search(value):
                raise PiiLeak(f"{path}: строка похожа на персональные данные")
        if len(value) > max_len:
            raise PiiLeak(f"{path}: длинный текст в снимке")
        return
    raise PiiLeak(f"{path}: неожиданный тип {type(value).__name__}")
