# -*- coding: utf-8 -*-
"""Бот говорит с владельцем по-русски и теми же словами, что мини-апп.

Две болезни, которые здесь закрыты.

1. Английские подписи кнопок. Владелец английский не понимает (CLAUDE.md,
   первые строки), а в боте оставались «Bot Factory», «Dry Run», «Global
   Presence», «Recovery Engine», «Broadcast», «workspace», «Free Mode» и ещё
   полторы сотни. Кнопка — самый заметный текст продукта: её читают до того,
   как решат нажать.

2. Один модуль под двумя именами. Бот звал раздел «Content Mesh», мини-апп —
   «Сеть контента». Человек, перешедший из бота в мини-апп, искал раздел,
   которого там «нет». Поэтому второй тест требует буквального совпадения
   названий с плитками каталога мини-аппа.

Допускаются только технические обозначения, у которых нет русского имени:
имена сторонних продуктов и библиотек (Telegram, BotFather, Telethon,
Railway), форматы (JSON, CSV, ZIP), поля Telegram (username, bio) и
устоявшиеся сокращения (API, SEO, 2FA). Список ниже — закрытый: новое
английское слово в подписи валит тест, и это намеренно.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "bot"
MINIAPP = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")

# Технические обозначения без русского эквивалента. Пополнять осознанно:
# «нет русского слова», а не «лень переводить».
KEEP = {
    # продукты, сервисы, библиотеки
    "infragram", "telegram", "botfather", "telethon", "pyrogram", "railway",
    # «oauth» убран из списка 30.11.2026: это не название продукта, а жаргон
    # протокола, и владельцу он не говорит ничего. Кнопки «Gmail OAuth» и
    # «Outlook OAuth» в модуле жалоб стали «Вход через Gmail/Outlook», тексты
    # ящиков почты — «вход через Google или Microsoft». Разрешать это слово
    # дальше значит разрешать ему вернуться.
    "claude", "gpt", "gmail", "outlook", "cf", "tdata", "spintax",
    "excel", "usdt", "ton", "wallet",
    # форматы и протоколы
    "json", "csv", "zip", "url", "ip", "html", "md", "txt", "pdf", "session",
    "string", "qr",
    # поля и сущности Telegram
    "username", "bio", "premium", "stars", "story", "bm",
    # сокращения
    "api", "seo", "smm", "ai", "ui", "tg", "id", "crm", "dm", "ctr", "fa",
    "sms", "email",
    "trc", "ua", "ru", "en", "os",
    # названия тарифов (совпадают с ключами в БД)
    "enterprise", "starter", "pro", "free",
    # разметка и команды, которые пользователь вводит как есть
    "b", "i", "https", "http", "t", "me", "start", "help", "menu", "code",
    # служебное
    "user", "autoreg", "batch", "owner", "count", "country",
}

_WORD = re.compile(r"[A-Za-z][A-Za-z\-']+")
# kb.button(text="…") и text=f"…" — подпись кнопки, самый видимый текст бота.
_BTN = re.compile(r'text=f?(["\'])(.*?)\1', re.S)


def _labels():
    """(файл, строка, подпись) для каждой подписи кнопки в боте."""
    out = []
    for path in sorted(BOT.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        for m in _BTN.finditer(src):
            line = src[: m.start()].count("\n") + 1
            out.append((path.relative_to(ROOT), line, m.group(2)))
    return out


def _english(label: str) -> list[str]:
    """Английские слова в подписи. Подстановки f-строк вырезаны: там значения
    из БД, а не текст, который писал разработчик."""
    clean = re.sub(r"\{[^{}]*\}", " ", label)
    # Хвостовой дефис — часть русского слова («SEO-аудит»), а не английского.
    return [w for w in _WORD.findall(clean) if w.lower().strip("-'") not in KEEP]


def test_detector_actually_sees_labels():
    """Анти-пустота: если бы регулярка перестала находить подписи, оба теста
    ниже проходили бы на пустом множестве и ничего не стерегли."""
    labels = _labels()
    assert len(labels) > 1500, f"подписей найдено всего {len(labels)} — сломан разбор"
    files = {str(f) for f, _, _ in labels}
    assert len(files) > 50, f"подписи найдены лишь в {len(files)} файлах — сломан обход"
    # и детектор английского действительно срабатывает на английском
    assert _english("🔄 Recovery Engine") == ["Recovery", "Engine"]
    assert _english("🔄 Восстановление") == []
    assert _english("📊 Отчёт {name}") == [], "подстановки не должны попадать в находки"
    assert _english("📈 SEO-аудит") == [], "хвостовой дефис не делает слово английским"


def test_bot_buttons_are_russian():
    bad = [
        f"    {f}:{line}: «{lbl}» → {en}"
        for f, line, lbl in _labels()
        if (en := _english(lbl))
    ]
    assert not bad, (
        "английские подписи кнопок бота (владелец английский не понимает):\n"
        + "\n".join(bad)
    )


# Модуль → как его зовёт плитка каталога мини-аппа. Бот обязан звать так же.
SAME_NAME = [
    "Сеть контента", "Авто-воронки", "Нарратив", "Клон и адаптация",
    "ИИ Память", "Призрак", "Защита аккаунтов", "Агент роста", "Разведка рекламы",
    "Звёзды", "Ноды", "Рой", "Фабрика",
    "Массовые жалобы", "Топология",
]
# «Публикация / рассылка» — вход на экране «Рассылки» и пункт создания операции.
# «Персоны» — вкладка модуля «Профили» под тем же именем.
# «ДНК аудитории» — вкладка модуля «Аналитика аудитории» под тем же именем.
# «Фабрика ботов» и «Фабрика каналов» в мини-аппе — вкладки одной «Фабрики»
# (tests/test_merged_modules.py): бот, называющий их полностью, ведёт туда же.


def test_bot_and_miniapp_call_modules_the_same():
    """Имя модуля в боте и в мини-аппе — одно и то же слово.

    Проверяется в обе стороны: имя есть в каталоге мини-аппа И встречается в
    текстах бота. Разъедутся — человек, перешедший из бота в мини-апп, не
    найдёт раздел.
    """
    bot_text = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(BOT.rglob("*.py"))
    )
    # Плитка каталога или вкладка модуля (SCREEN_MODULES): «Авто-воронки»
    # теперь вкладка модуля «Сценарии», а не отдельная плитка.
    missing_miniapp = [n for n in SAME_NAME
                       if f">{n}</div>" not in MINIAPP
                       and not re.search(r"label:'[^']*" + re.escape(n) + "'", MINIAPP)]
    assert not missing_miniapp, (
        "нет такой плитки в каталоге мини-аппа (переименовали?): "
        + ", ".join(missing_miniapp)
    )
    missing_bot = [n for n in SAME_NAME if n not in bot_text]
    assert not missing_bot, (
        "бот зовёт модуль иначе, чем мини-апп: " + ", ".join(missing_bot)
    )


# Английские названия модулей: бот писал их прямо в тексте сообщений
# («⚡ <b>Auto-Funnel</b>», «👻 <b>Ghost Engine</b>», «🗺️ <b>Topology Map</b>»),
# даже там, где кнопка рядом уже была русской. Заголовок экрана владелец читает
# первым, поэтому он важнее кнопки.
ENGLISH_MODULE_NAMES = [
    "Bot Factory", "Channel Factory", "Ecosystem Factory", "Global Presence",
    "Content Mesh", "Ghost Engine", "Auto-Funnel", "Topology Map",
    "Recovery Engine", "Health Center", "Intelligence Report", "Keyword Gap",
    "Mass Publish", "Free Mode", "Strike Module", "Copilot", "Failover",
    "Workspace", "Swarm", "Broadcast", "Dry Run",
    # Обход 23.11.2026: заголовки экранов, у которых кнопка в меню уже русская.
    "Growth Agent", "Account Cleaner", "Account Warming", "Audience DNA",
    "Narrative Engine", "Persona Ecosystem", "Stars Yield", "Presence Pack",
    "Autonomous Gate", "Node Thread", "Ecosystem Brain", "Nearby People",
    "String Session", "Session файл", "Публикация Story", "Массовый join",
    "Массовый leave", "Reader", "Reactor", "Commenter",
    "CF relay", "Hot —", "Warm —", "Cold —", "Lost —", "Entry", "Conversion:",
    "Retention", "Score:", "ReadHistory", "Visibility",
]
_CYR = re.compile(r"[А-Яа-яЁё]")


def _human_strings():
    """Строковые литералы с кириллицей — то есть тексты для человека.

    Докстринги исключены: их читает разработчик. Строки без кириллицы тоже
    (callback_data, ключи словарей, SQL) — но с оговоркой: кусок f-строки может
    быть без кириллицы, поэтому куски одной f-строки склеиваются обратно.
    """
    import ast as _ast

    out = []
    for path in sorted(BOT.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        tree = _ast.parse(src)
        docs = set()
        for node in _ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(node, (_ast.Module, _ast.ClassDef, _ast.FunctionDef,
                                 _ast.AsyncFunctionDef)) and body:
                first = body[0]
                if isinstance(first, _ast.Expr) and isinstance(first.value, _ast.Constant) \
                        and isinstance(first.value.value, str):
                    docs.add((first.value.lineno, first.value.col_offset))
        for node in _ast.walk(tree):
            if isinstance(node, _ast.JoinedStr):
                text = "".join(
                    v.value for v in node.values
                    if isinstance(v, _ast.Constant) and isinstance(v.value, str)
                )
            elif isinstance(node, _ast.Constant) and isinstance(node.value, str):
                if (node.lineno, node.col_offset) in docs:
                    continue
                text = node.value
            else:
                continue
            if _CYR.search(text):
                out.append((path.relative_to(ROOT), node.lineno, text))
    return out


def test_message_texts_call_modules_in_russian():
    """В тексте сообщения модуль зовётся так же, как на кнопке и в мини-аппе."""
    strings = _human_strings()
    assert len(strings) > 2000, f"строк-сообщений найдено {len(strings)} — сломан разбор"
    bad = []
    for f, line, text in strings:
        hit = [n for n in ENGLISH_MODULE_NAMES if n in text]
        if hit:
            bad.append(f"    {f}:{line}: {text[:70]!r} → {hit}")
    assert not bad, (
        "английские названия модулей в текстах бота:\n" + "\n".join(sorted(set(bad)))
    )


_SLANG = re.compile(r"(?<![а-яё])(юзер(ов|ам|а|у|ы)?(?![а-яё])|юз\.)|\bscore \{")


def test_no_user_slang_or_score_label_in_bot_texts():
    """«Рассылка всем юзерам», «1 234 юз. / score 0.812» — жаргон и английская
    подпись вместо «пользователей», «чел.» и «оценка»."""
    bad = []
    for p in sorted(BOT.rglob("*.py")):
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if _SLANG.search(line):
                bad.append(f"{p.relative_to(BOT)}:{n}: {line.strip()[:90]}")
    assert not bad, "жаргон в текстах бота:\n" + "\n".join(bad)


def test_slang_probe_sees_known_examples_and_spares_username():
    assert _SLANG.search('kb.button(text="🚫 Заблокировать юзера")')
    assert _SLANG.search('f"{label} — {n} юз. / score {s:.3f}"')
    assert not _SLANG.search('"Введите юзернейм (без @)"')


# «{username}» — не английское слово в подписи, а ОБРАЗЕЦ подстановки,
# который владелец вписывает в текст приветствия как есть (/welcome). То же,
# что и «@username» в примерах ввода: переводить его нельзя, иначе подстановка
# перестанет работать. Поэтому фигурная скобка слева исключает совпадение.
_BARE_USERNAME = re.compile(r"(?<![@_{\w/.])[Uu]sername(?![_\w(=}])")


def _russian_literal_parts(src: str):
    """Литеральные куски строк с кириллицей (без кода внутри {…} f-строк,
    без докстрингов и SQL)."""
    import ast
    import io
    import tokenize
    tree = ast.parse(src)
    doc_lines = {
        n.body[0].value.lineno for n in ast.walk(tree)
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and n.body and isinstance(n.body[0], ast.Expr)
        and isinstance(getattr(n.body[0], "value", None), ast.Constant)
    }
    lines = src.split("\n")
    kinds = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1)}
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type not in kinds:
            continue
        if tok.type == tokenize.STRING and tok.start[0] in doc_lines:
            continue
        text = tok.string if tok.type == tokenize.STRING else lines[tok.start[0] - 1]
        if not re.search(r"[А-Яа-яЁё]", text) or re.search(r"SELECT|FROM |first_name", tok.string):
            continue
        yield tok.start[0], tok.string


def test_no_bare_english_username_in_bot_texts():
    """«⏭ Без username», «Введите username» — английское слово в тексте для
    владельца; по-русски «юзернейм». «@username» в примерах — это образец
    ввода, его не трогаем."""
    bad = []
    for p in sorted(BOT.rglob("*.py")):
        if p.name == "ai_tools.py":
            continue
        for ln, part in _russian_literal_parts(p.read_text(encoding="utf-8")):
            if _BARE_USERNAME.search(part):
                bad.append(f"{p.relative_to(BOT)}:{ln}: {part.strip()[:90]}")
    assert not bad, "английское «username» в тексте:\n" + "\n".join(bad)


def test_username_probe_sees_a_known_example():
    src = 'kb.button(text="⏭ Без username")\nx = f"Юзер @{username} — пример @username"\n'
    hits = [part for _, part in _russian_literal_parts(src) if _BARE_USERNAME.search(part)]
    assert hits == ['"⏭ Без username"']


def test_username_probe_spares_a_substitution_sample():
    """Образец подстановки в фигурных скобках — не английское слово."""
    src = 'x = "приветствие ({username}, {name}, {chat})"\n'
    hits = [part for _, part in _russian_literal_parts(src) if _BARE_USERNAME.search(part)]
    assert hits == [], "образец подстановки принят за английское слово"


_ENGLISH_LABELS = re.compile(
    r"(?<![\w@/_.-])(trust|Trust score|risk|Mass Ops|Health Dashboard|snippet|"
    r"search authority|authority|invite link|safe pacing|pacing_mode=safe|flood|Join|"
    r"Free|FREE|User ID|Chat ID|CTA|About|Bio|bio|\[enterprise\]|retention score|freshness score|quality score|"
    r"Host-Server|Strike Module)(?![\w_-])"
)


def test_no_english_labels_in_bot_texts():
    """«trust 0.42», «risk 70%», «Откройте Mass Ops», «snippet в поиске» —
    подписи, которых владелец не прочтёт. Названия чужих продуктов
    (Railway Dashboard, Telegram Trust &amp; Safety) — не подписи, их не трогаем."""
    bad = []
    for p in sorted(BOT.rglob("*.py")):
        if p.name == "ai_tools.py":
            continue
        for ln, part in _russian_literal_parts(p.read_text(encoding="utf-8")):
            text = re.sub(r"<[^>]*>", "", part).replace("Trust &amp; Safety", "")
            if _ENGLISH_LABELS.search(text):
                bad.append(f"{p.relative_to(BOT)}:{ln}: {part.strip()[:90]}")
    assert not bad, "английские подписи в тексте:\n" + "\n".join(bad)


def test_english_label_probe_sees_known_examples():
    for s in ('f"🔴 {name} — trust {t:.2f}"', '"⚙️ Открыть Mass Ops"', '"или invite link"'):
        assert _ENGLISH_LABELS.search(s), s
    assert not _ENGLISH_LABELS.search('"доверие {trust_score:.2f}"')


_SERVICE_LABELS = re.compile(
    r"(?<![\w@/_.-])(trust|Trust score|Mass Ops|Health Dashboard|failure rate|"
    r"success rate|retention|Bulk Join|bio|Host-Server|Strike Module|Strike)(?![\w_-])"
)


# Модуль в меню бота называется «⚔️ Массовые жалобы», а «🖥️ Аренда сервера» —
# не «Host-Server» (23.11.2026: «Strike Module активирован! Перейти: /menu →
# ⚔️ Strike» — такой кнопки в меню нет). Исключения: рекламные посты канала
# платформы (brand_injection, botmother_channel) — отдельный текст для
# подписчиков канала, и ручки мини-аппа (mini_app_protection) — их ведёт
# поток мини-аппа.
_SERVICE_LABEL_EXEMPT = {"brand_injection.py", "botmother_channel.py", "mini_app_protection.py"}


def test_no_english_labels_in_service_texts_for_the_owner():
    """Советы и алерты, которые сервисы присылают владельцу («Trust score
    ниже 0.3», «Высокий failure rate», «Откройте Health Dashboard»). Строки
    журнала (log.*) владельцу не показываются — их не проверяем. Тексты
    ошибок вида «peer flood» сюда не входят: по ним классифицируют отказ."""
    services = ROOT / "services"
    bad = []
    for p in sorted(services.rglob("*.py")):
        if p.name in _SERVICE_LABEL_EXEMPT:
            continue
        src = p.read_text(encoding="utf-8")
        lines = src.split("\n")
        for ln, part in _russian_literal_parts(src):
            if re.search(r"log\.|log_exc|logger|exc_swallow|UPDATE |--", lines[ln - 1] + part):
                continue
            if "|" in part:
                continue  # шаблон распознавания запроса («Strike|жалоб»), не подпись
            if _SERVICE_LABELS.search(re.sub(r"<[^>]*>", "", part)):
                bad.append(f"{p.relative_to(services)}:{ln}: {part.strip()[:90]}")
    assert not bad, "английские подписи в текстах сервисов:\n" + "\n".join(bad)


def test_service_label_probe_sees_known_examples():
    for s in ('f"Trust score ниже {x}"', '"Высокий failure rate:"', '"Смена bio"',
              '"Перейти: /menu → ⚔️ Strike"', '"🖥️ <b>Модуль Host-Server активирован!</b>"'):
        assert _SERVICE_LABELS.search(s), s
    assert not _SERVICE_LABELS.search('f"доверие {trust_score:.2f}"')
