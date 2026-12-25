"""Виды компонентов пространства и их договоры. Чистые данные.

Компонент знает не только свои поля, но и СМЫСЛ: какие возможности даёт
участнику (`gives`) и что должно быть в пространстве, чтобы он работал
(`needs`). По этим договорам граф связей не рисуют руками — он вычисляется, а
проверка, двойник и сборка по описанию читают один и тот же источник.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from services import community_templates as ct


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"        # text | long | bool | int | list | enum
    limit: int = 200
    default: Any = ""
    options: tuple[tuple[str, str], ...] = ()


# ── Возможности: что человек может сделать в сообществе ─────────────────────
CAPS: dict[str, str] = {
    "orient": "понять, что где находится",
    "rules": "узнать правила",
    "greet": "представиться",
    "talk": "общаться",
    "ask": "задать вопрос",
    "answers": "найти готовый ответ",
    "learn": "изучить материалы",
    "practice": "сдать задание",
    "news": "следить за новостями",
    "events": "узнать о встречах",
    "place_offer": "разместить предложение",
    "browse_offer": "выбрать предложение",
    "place_request": "оставить заявку",
    "browse_request": "найти заявки",
    "place_job": "разместить вакансию",
    "find_job": "найти работу",
    "project": "собрать команду на проект",
    "partner": "найти партнёра",
    "case": "поделиться опытом",
    "trust": "проверить отзывы",
    "feedback": "предложить идею",
}


@dataclass(frozen=True)
class Func:
    """Назначение раздела."""
    title: str
    emoji: str
    gives: tuple[str, ...]
    purpose: str
    needs: tuple[str, ...] = ()
    closed: bool = False      # пишут только администраторы
    listing: str = ""         # заявки через команду бота
    general: bool = False
    rules: tuple[str, ...] = ()
    stems: str = ""           # основы слов: по ним узнаём раздел в описании


FUNCS: dict[str, Func] = {
    "rules": Func("Правила и навигация", "📌", ("orient", "rules"),
                  "Правила сообщества и карта разделов.", closed=True,
                  stems=r"правил\w*|навигаци\w*|headquarters"),
    "news": Func("Новости", "📢", ("news",), "Объявления администрации.", closed=True,
                 stems=r"новост\w*|объявлени\w*|анонс\w*|announcements?|news"),
    "chat": Func("Общий чат", "💬", ("talk", "ask"), "Свободное общение участников.", general=True,
                 stems=r"общ\w+ чат\w*|чат\w* для общения|общени\w*|болталк\w*|флудилк\w*|general"),
    "intro": Func("Знакомства", "👋", ("greet",), "Новые участники рассказывают о себе.",
                  rules=("Напишите, кто вы, чем занимаетесь и что ищете",),
                  stems=r"знакомств\w*|представ(?:ить|лени|ля)\w*|нетворкинг\w*|networking"),
    "faq": Func("Вопросы и ответы", "❓", ("answers",), "Ответы на частые вопросы.", closed=True,
                stems=r"част\w+ вопрос\w*|faq|чаво|вопрос\w* и ответ\w*"),
    "kb": Func("База знаний", "📚", ("learn", "answers"), "Проверенные материалы и инструкции.", closed=True,
               stems=r"баз\w* знаний|материал\w*|гайд\w*|инструкци\w*|урок\w*|лекци\w*|обуч\w*|курс\w*|knowledge base"),
    "help": Func("Помощь", "🛟", ("ask",), "Вопросы участников, на которые отвечают люди.",
                 rules=("Один вопрос — одно сообщение", "Опишите, что уже пробовали"),
                 stems=r"поддержк\w*|помощ\w*|техподдержк\w*|вопрос\w*|консультаци\w*"),
    "offers": Func("Предложения", "🛒", ("place_offer", "browse_offer"),
                   "Товары и услуги участников после проверки.", needs=("rules", "trust"),
                   closed=True, listing="offer",
                   rules=("Подайте предложение командой /offer", "Укажите цену и условия"),
                   stems=r"маркетплейс\w*|барахолк\w*|предложени\w*|услуг\w*|товар\w*|продаж\w*|объявлени\w* о продаже|marketplace"),
    "requests": Func("Заявки", "🔎", ("place_request", "browse_request"),
                     "Кто что ищет: заявки заказчиков.", needs=("rules",), closed=True, listing="request",
                     rules=("Подайте заявку командой /request", "Укажите срок и бюджет"),
                     stems=r"заявк\w*|заказ(?!чик)\w*|запрос\w*|тендер\w*"),
    "jobs": Func("Вакансии", "💼", ("place_job", "find_job"), "Работа и исполнители.",
                 needs=("rules",), closed=True, listing="job",
                 rules=("Разместите вакансию командой /job", "Укажите задачу и оплату"),
                 stems=r"ваканси\w*|работ[аыуе]\b|резюме|найм\w*|jobs?"),
    "projects": Func("Проекты", "🚀", ("project",), "Идеи проектов и поиск команды.", listing="project",
                     rules=("Расскажите о проекте командой /project",),
                     stems=r"проект\w*|стартап\w*"),
    "partners": Func("Партнёрства", "🤝", ("partner",), "Поиск партнёров для общих дел.",
                     listing="partnership", rules=("Подайте заявку командой /partner",),
                     stems=r"партн[её]р\w*|коллаб\w*|коллаборац\w*|partnerships?"),
    "cases": Func("Кейсы и разборы", "🏆", ("case", "learn"), "Опыт с цифрами: что сделали и что вышло.",
                  rules=("Укажите период и результат", "Расскажите, что не сработало"),
                  stems=r"кейс\w*|разбор\w*|связк\w*|опыт\w*|case studies"),
    "events": Func("Встречи", "📅", ("events",), "Расписание встреч и эфиров.", closed=True,
                   stems=r"встреч\w*|расписани\w*|трансляци\w*|стрим\w*|мероприяти\w*|эфир\w*|вебинар\w*|созвон\w*|митап\w*|events?"),
    "reviews": Func("Отзывы", "⭐️", ("trust",), "Отзывы о сделках и участниках.",
                    rules=("Пишите только о своём опыте",),
                    stems=r"отзыв\w*|репутаци\w*|рейтинг\w*"),
    "ideas": Func("Идеи", "💡", ("feedback",), "Предложения по развитию сообщества.",
                  stems=r"иде[яийю]\w*|обратн\w+ связ\w*|пожелани\w*"),
    "homework": Func("Домашние задания", "📝", ("practice",), "Сдача и проверка заданий.",
                     stems=r"домашк\w*|домашн\w+ задани\w*|задани\w*"),
    "topic": Func("Тема", "🗂", ("talk",), "Тематическое обсуждение."),
}


@dataclass(frozen=True)
class Persona:
    title: str
    emoji: str
    goals: tuple[str, ...]
    stems: str
    media: bool = False       # для цели нужно вложение или ссылка


PERSONAS: dict[str, Persona] = {
    "newcomer": Persona("Новичок", "🙋", ("orient", "rules", "ask"), r"нович\w*|начинающ\w*"),
    "member": Persona("Участник", "🙂", ("talk",), r"участник\w*|единомышленник\w*"),
    "seller": Persona("Продавец", "🧑‍💼", ("place_offer", "rules"),
                      r"продав\w*|исполнител\w*|фрилансер\w*|мастер(?!ск)\w*|поставщик\w*", media=True),
    "buyer": Persona("Покупатель", "🛍", ("browse_offer", "trust"), r"покупател\w*|заказчик\w*"),
    "jobseeker": Persona("Соискатель", "🧭", ("find_job",), r"соискател\w*|ищ\w+ работу"),
    "employer": Persona("Работодатель", "🏢", ("place_job",), r"работодател\w*|нанимател\w*"),
    "student": Persona("Ученик", "🎓", ("learn", "ask"), r"учени\w*|студент\w*|слушател\w*"),
    "expert": Persona("Эксперт", "🧠", ("case", "talk"), r"эксперт\w*|профессионал\w*|специалист\w*", media=True),
    "client": Persona("Клиент", "🤵", ("ask", "answers", "news"), r"клиент\w*|пользовател\w*|подписчик\w*"),
    "partner": Persona("Партнёр", "🤝", ("partner",), r"инвестор\w*|предпринимател\w*"),
}

# Настройки охраны: подписи — для экрана, ключи — community_templates.MODERATION_KEYS.
_GUARD: tuple[Field, ...] = (
    Field("antispam_links", "Удалять сообщения со ссылками", "bool", default=False),
    Field("antispam_forward", "Удалять пересланные сообщения", "bool", default=True),
    Field("captcha", "Проверка «я не бот» при входе", "bool", default=True),
    Field("captcha_timeout", "Время на проверку, сек", "int", 3600, 180),
    Field("antiflood", "Защита от частых сообщений", "bool", default=True),
    Field("flood_count", "Сколько сообщений считать частыми", "int", 3600, 7),
    Field("flood_window", "За сколько секунд", "int", 3600, 10),
    Field("newbie_restrict", "Новичкам нельзя вложения", "bool", default=False),
    Field("newbie_minutes", "Сколько минут действует запрет для новичков", "int", 3600, 10),
    Field("max_warns", "Предупреждений до наказания", "int", 3600, 3),
    Field("warn_action", "Наказание", "enum", default="mute",
          options=(("mute", "запрет писать"), ("ban", "блокировка"), ("kick", "исключение"))),
    Field("stopwords", "Запрещённые слова", "list", 200, []),
    Field("clean_join", "Скрывать «вступил в группу»", "bool", default=True),
    Field("clean_leave", "Скрывать «покинул группу»", "bool", default=True),
)

_FUNC_OPTS = tuple((k, f"{f.emoji} {f.title}") for k, f in FUNCS.items())
_LISTING_OPTS = (("", "обычный раздел"), ("offer", "предложения"), ("request", "запросы"), ("service", "услуги"),
                 ("job", "вакансии"), ("project", "проекты"), ("partnership", "партнёрства"))

TYPES: dict[str, dict[str, Any]] = {
    "group": {"title": "Группа", "emoji": "🏛", "single": True, "fields": (
        Field("title", "Название", limit=ct.MAX_CHAT_TITLE),
        Field("description", "Описание", "long", ct.MAX_CHAT_DESCRIPTION),
        Field("avatar_mode", "Аватар", "enum", default="keep",
              options=(("keep", "не менять"), ("generate", "нарисовать"), ("upload", "загруженный"))),
        Field("avatar_url", "Файл аватара", limit=500))},
    "rules": {"title": "Правила", "emoji": "📜", "single": True, "fields": (
        Field("text", "Текст правил", "long", ct.MAX_MESSAGE),
        Field("pin", "Закрепить", "bool", default=True))},
    "welcome": {"title": "Приветствие", "emoji": "👋", "single": True, "fields": (
        Field("enabled", "Включено", "bool", default=True),
        Field("text", "Текст, {username} — @ник участника", "long", 2000),
        Field("steps_title", "Заголовок требований к новичку", "text", 120),
        Field("steps", "Требования к новичку (выделяются в приветствии)", "list", 300, []),
        Field("footer", "Подвал с командами", "long", 600),
        Field("buttons", "Кнопки в виде Текст|section ключ или Текст|ссылка", "list", 300, []),
        Field("ttl", "Удалять через, сек (0 — не удалять)", "int", 86400, 0))},
    "guard": {"title": "Защита от спама", "emoji": "🛡", "single": True, "fields": _GUARD},
    "access": {"title": "Права участников", "emoji": "🔑", "single": True, "fields": tuple(
        Field(k, ct.PERMISSION_LABELS[k], "bool", default=ct._perm()[k]) for k in ct.PERMISSION_KEYS)},
    "nav": {"title": "Навигация", "emoji": "🧭", "single": True, "fields": (
        Field("enabled", "Включена", "bool", default=True),
        Field("pin", "Закрепить", "bool", default=True),
        Field("title", "Заголовок", limit=200))},
    "commands": {"title": "Команды бота", "emoji": "⌨️", "single": True, "fields": (
        Field("enabled", "Показывать меню команд", "bool", default=True),)},
    "section": {"title": "Раздел", "emoji": "🧱", "single": False, "fields": (
        Field("title", "Название", limit=ct.MAX_TOPIC_TITLE - 4),
        Field("emoji", "Значок", limit=8),
        Field("func", "Назначение", "enum", default="topic", options=_FUNC_OPTS),
        Field("purpose", "Зачем раздел", limit=500),
        Field("description", "Что здесь публикуют", "long", 1000),
        Field("rules", "Правила раздела", "list", 500, []),
        Field("welcome", "Подсказка в начале раздела", "long", 1000),
        Field("closed", "Пишут только администраторы", "bool", default=False),
        Field("general", "Это общий чат", "bool", default=False),
        Field("listing", "Приём заявок", "enum", default="", options=_LISTING_OPTS),
        Field("enabled", "Раздел включён", "bool", default=True),
        Field("lang", "Язык раздела", limit=8),
        Field("color", "Цвет значка", "int", 0xFFFFFF, 0))},
    "post": {"title": "Материал", "emoji": "📄", "single": False, "parent": "section", "fields": (
        Field("title", "Заголовок", limit=200),
        Field("body", "Текст", "long", ct.MAX_MESSAGE),
        Field("pin", "Закрепить", "bool", default=False))},
    "persona": {"title": "Роль", "emoji": "🙂", "single": False, "fields": (
        Field("role", "Кто это", "enum", default="member",
              options=tuple((k, f"{p.emoji} {p.title}") for k, p in PERSONAS.items())),)},
    # Личное рабочее пространство: страницы из зарегистрированных модулей.
    "page": {"title": "Страница", "emoji": "📄", "single": False, "fields": (
        Field("title", "Название", limit=60), Field("emoji", "Значок", limit=8))},
    "tile": {"title": "Модуль", "emoji": "🔹", "single": False, "parent": "page", "fields": (
        Field("ref", "Модуль", limit=80), Field("label", "Своя подпись", limit=60))},
}

KINDS = {"community": "Сообщество", "workbench": "Рабочее пространство"}
KIND_TYPES = {
    "community": ("group", "rules", "welcome", "guard", "access", "nav", "commands", "section", "post", "persona"),
    "workbench": ("page", "tile"),
}
SINGLES = tuple(t for t, d in TYPES.items() if d["single"])
META_FIELDS: dict[str, Field] = {
    "title": Field("title", "Название проекта", limit=128),
    "goal": Field("goal", "Назначение", "long", 3000),
    "lang": Field("lang", "Язык", limit=8, default="ru"),
    "max_sections": Field("max_sections", "Не больше разделов", "int", ct.MAX_SECTIONS, 0),
    "tpl_kind": Field("tpl_kind", "Вид шаблона", limit=40),
    "tpl_description": Field("tpl_description", "Описание шаблона", limit=500),
    "tpl_title": Field("tpl_title", "Название шаблона", limit=500),
    "tpl_key": Field("tpl_key", "Ключ шаблона", limit=500),
}


def field_of(node_type: str, key: str) -> Field | None:
    return next((f for f in TYPES[node_type]["fields"] if f.key == key), None)


def catalog(kind: str = "community") -> dict[str, Any]:
    """Описание полей для экрана: он только рисует, подписи — с сервера."""
    return {
        "types": {t: {"title": TYPES[t]["title"], "emoji": TYPES[t]["emoji"], "single": TYPES[t]["single"],
                      "fields": [{"key": f.key, "label": f.label, "kind": f.kind, "limit": f.limit,
                                  "options": [list(o) for o in f.options]}
                                 for f in TYPES[t]["fields"] if f.key not in ("color", "avatar_url", "lang")]}
                  for t in KIND_TYPES[kind]},
        "caps": CAPS,
    }
