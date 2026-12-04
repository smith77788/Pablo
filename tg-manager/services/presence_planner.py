"""Presence Planner: генератор текстов инфраструктуры (названия/username/описания).

Не «одно название на всё», а ГЕНЕРАТОР: паттерн может быть ПУЛОМ шаблонов (по
одному на строку) — для каждого города детерминированно выбирается один вариант,
плюс токены уникальности ({randN}, {N} цифр). Детерминизм по (city, index) →
предпросмотр СОВПАДАЕТ с тем, что реально создастся (класс #4: честный предпросмотр).

Токены в шаблоне:
    {{CITY}} {{CITY_NAME}} {{CITY_GEN}} {{CITY_LOC}} {{CITY_SLUG}} {{CITY_ABBR}}
    {{SCOPE}} {{SCOPE_GEN}} {{SCOPE_LOC}} {{SCOPE_SLUG}}
    {{REGION}} {{COUNTRY}} {{COUNTRY_CODE}} {{COUNTRY_SLUG}} {{LANGUAGE}} {{INDEX}}
    {randN} — N случайных символов (без похожих: без i,l,o,1,0); {rand} = 4
    {N}     — N случайных цифр (например {2} → «47», {3} → «182»)
Пул шаблонов: несколько строк (или через `|`) — на город берётся один по сид-хешу.
"""

from __future__ import annotations

import hashlib
import random
import re

from services.strict_username_format import UsernameFormatError
from services.geo_username_fallback import Order, allocate_alternatives, single_character_candidates
from services.username_engine import (
    is_valid_username,
    normalize_username,
    slugify,
    transliterate,
)

# Символы без визуально похожих (i,l,o,1,0) — как в username_engine.
_RAND_ALNUM = "abcdefghjkmnpqrstuvwxyz23456789"
_DIGITS = "0123456789"

# Сокращения крупных городов (msk/spb/ekb…) — доступны как {{CITY_ABBR}}.
# Отсутствует в словаре → fallback на city_slug.
_CITY_ABBR: dict[str, str] = {
    "moscow": "msk",
    "saint_petersburg": "spb",
    "yekaterinburg": "ekb",
    "novosibirsk": "nsk",
    "nizhny_novgorod": "nn",
    "kazan": "kzn",
    "chelyabinsk": "chel",
    "samara": "smr",
    "omsk": "omsk",
    "rostov_on_don": "rnd",
    "ufa": "ufa",
    "krasnoyarsk": "krsk",
    "voronezh": "vrn",
    "perm": "perm",
    "volgograd": "vlg",
    "krasnodar": "krd",
    "saratov": "srt",
    "tyumen": "tmn",
    "vladivostok": "vdk",
    "sochi": "sochi",
}

_RE_RAND = re.compile(r"\{rand(\d*)\}")
_RE_DIGITS = re.compile(r"\{(\d+)\}")


def _seed_int(*parts: object) -> int:
    """Детерминированный int-сид из частей (стабилен между preview и запуском)."""
    raw = "|".join(str(p) for p in parts)
    return int(hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()[:12], 16)


def _seeded_rng(*parts: object) -> random.Random:
    return random.Random(_seed_int(*parts))


def _split_top_level(line: str, sep: str = "|") -> list[str]:
    """Разбить строку по `sep`, ИГНОРИРУЯ разделители внутри фигурных скобок.

    `|` служит сразу двум механизмам вариативности: разделяет шаблоны в пуле и
    альтернативы в spintax-группе `{Новости|Вести}`. Наивный `split("|")` рвал
    группу на мусор (`'{Новости'` + `'Вести} …'`), и заметно это было только по
    кривым названиям уже созданных каналов.
    """
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in line:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def split_pool(text: str) -> list[str]:
    """Пул шаблонов из текста: по строкам и `|`, без пустых. Один шаблон → [шаблон].

    Разделитель `|` внутри `{...}` не считается границей шаблона — это
    spintax-альтернатива, а не второй шаблон пула.
    """
    out: list[str] = []
    for line in (text or "").replace("\r", "").split("\n"):
        for part in _split_top_level(line):
            p = part.strip()
            if p:
                out.append(p)
    return out


def expand_random_tokens(text: str, rng: random.Random) -> str:
    """Заменить {randN}/{rand} и {N} на случайные строки из данного rng."""
    def _rand(m: re.Match) -> str:
        n = int(m.group(1)) if m.group(1) else 4
        n = max(1, min(n, 12))
        return "".join(rng.choice(_RAND_ALNUM) for _ in range(n))

    def _digits(m: re.Match) -> str:
        n = max(1, min(int(m.group(1)), 12))
        return "".join(rng.choice(_DIGITS) for _ in range(n))

    text = _RE_RAND.sub(_rand, text)
    text = _RE_DIGITS.sub(_digits, text)
    return text


def render_pattern(pattern: str, geo: dict, rng: random.Random | None = None) -> str:
    """Подставить {{PLACEHOLDER}} из geo и раскрыть токены уникальности. Не падает.

    `scope` — имя гео-узла на его уровне (страна/регион/город); служит фолбэком для
    {{CITY}}/{{CITY_NAME}}, чтобы шаблон «Новости {{CITY_NAME}}» работал и на
    федеральном узле без города (иначе название схлопнулось бы в «Новости»).
    `rng` задаёт детерминизм случайных токенов (preview == запуск); None → свежий rng
    (годится для эхо-предпросмотра ввода).
    """
    scope = (geo.get("scope") or "").strip()
    scope_slug = geo.get("scope_slug") or slugify(scope)
    city = geo.get("city") or scope  # английский экзоним (Moscow, Vienna)
    country_slug = geo.get("country_slug") or slugify(geo.get("country", ""))
    # {{CITY_NAME}} = нативное название (Москва, Київ, Wien), fallback → английское
    city_native = geo.get("city_native") or geo.get("city") or scope or ""

    # ЛАТИНИЦА ИЗ НАТИВНОГО ИМЕНИ. Пресеты хранят city=английский экзоним
    # («Moscow»), но в поиске Telegram русскоязычная аудитория набирает «Moskva»,
    # а не «Moscow» — экзоним нерелевантен. Поэтому {{CITY}} (в модале подписан
    # «лат.») и {{CITY_SLUG}} берём ТРАНСЛИТЕРАЦИЕЙ нативного: Москва→Moskva/
    # moskva. Для алфавитов без таблицы транслита (греческий, арабский)
    # transliterate даёт мусор ('_____') — тогда честный фолбэк на экзоним/слаг.
    _lat_raw = transliterate(city_native)
    if _lat_raw and re.search(r"[A-Za-z]", _lat_raw):
        # Читаемый вид: заглавная после начала и каждого разделителя (-, _, пробел).
        city_latin = re.sub(
            r"(^|[\s\-_])([a-z])",
            lambda m: m.group(1) + m.group(2).upper(), _lat_raw)
    else:
        city_latin = city  # нетранслитерируемо → английский экзоним
    _native_slug = slugify(city_native)
    # Английский слаг храним отдельно: по нему идут аббревиатуры (_CITY_ABBR
    # ключами «moscow», «saint_petersburg») и фолбэк, если нативный слаг пуст.
    en_slug = geo.get("city_slug") or slugify(geo.get("city", "")) or scope_slug
    city_slug = _native_slug or en_slug or "x"
    # Узел района (geo_data.expand_city_to_districts) несёт район в слаге
    # («sochi_adler»). Слаг из нативного имени города («sochi») его терял, и
    # все районы города получали ОДИН username — второй и дальше не создавались
    # (занято). Район возвращаем в слаг.
    _district = geo.get("district_slug")
    if _district and _native_slug and not city_slug.endswith("_" + _district):
        city_slug = f"{_native_slug}_{_district}"
    city_abbr = _CITY_ABBR.get(en_slug) or _CITY_ABBR.get(city_slug) or city_slug
    # Падежи нужны, чтобы шаблон читался по-русски: «Работа в {{CITY_LOC}}» →
    # «Работа в Москве», «Новости города {{CITY_GEN}}» → «…города Самары».
    # Для нерусских названий склонятели возвращают исходную форму.
    from services import ru_morph

    replacements = {
        "{{CITY}}": city_latin,
        "{{CITY_EN}}": city,
        "{{CITY_NAME}}": city_native,
        "{{CITY_GEN}}": ru_morph.genitive(city_native),
        "{{CITY_LOC}}": ru_morph.prepositional(city_native),
        "{{SCOPE}}": scope or city_native,
        "{{SCOPE_GEN}}": ru_morph.genitive(scope or city_native),
        "{{SCOPE_LOC}}": ru_morph.prepositional(scope or city_native),
        "{{SCOPE_SLUG}}": scope_slug or city_slug,
        "{{COUNTRY}}": geo.get("country") or "",
        "{{REGION}}": geo.get("region") or "",
        "{{LANGUAGE}}": geo.get("language") or "",
        "{{COUNTRY_CODE}}": (geo.get("country_code") or "").upper(),
        "{{CITY_SLUG}}": city_slug,
        "{{CITY_ABBR}}": city_abbr,
        "{{COUNTRY_SLUG}}": country_slug,
        "{{INDEX}}": str(geo.get("index", 1)),
    }
    for key, val in replacements.items():
        pattern = pattern.replace(key, val)
    # «о Адлерском» → «об Адлерском»: выбрать форму предлога можно только
    # ПОСЛЕ подстановки — в шаблоне на этом месте стоит плейсхолдер.
    pattern = ru_morph.fix_prepositions(pattern)
    return expand_random_tokens(pattern, rng or random.Random())


def _pick_geo_pattern(pattern: str, *, city_slug: str, index: int, kind: str) -> str:
    pool = split_pool(pattern)
    return pool[_seed_int(city_slug, index, kind + "pick") % len(pool)] if pool else ""


# Placeholders are indivisible, even when touching a literal or expanding to
# multiple words (e.g. "new_york"). Separators belong to the template positions.
_KEY_PART = re.compile(r"\{\{[A-Z_]+\}\}|\{(?:rand\d*|\d+)\}|[^\s_+\-{}\x00]+")


def _keyword_variants(
    template: str, geo: dict, count: int, rng: random.Random,
    *, order_parts: list[Order] | None = None,
) -> list[str]:
    parts = list(_KEY_PART.finditer(template))
    if not parts:
        return [render_pattern(template, geo, rng)]
    # Render each piece without breaking a substituted city into new keywords.
    # One renderer call preserves the random-token stream and geo lookups.
    values = render_pattern("\x00".join(p.group() for p in parts), geo, rng).split("\x00")
    if len(values) != len(parts):
        return [render_pattern(template, geo, rng)]
    separators = [template[a.end():b.start()] for a, b in zip(parts, parts[1:])] + [""]
    # Never materialize n! permutations. The allocator handles addresses when
    # the requested number of rows exceeds the available clean orders.
    # Deduplicate equal rendered values before traversal, without factorial work.
    keys = list(dict.fromkeys(values))
    ranks = {value: rank for rank, value in enumerate(keys)}
    order = sorted((ranks[v] for v in values))
    initial = [ranks[v] for v in values]
    from services.ru_morph import fix_prepositions

    # Start with the template's actual order, then lazily visit distinct orders.
    prefix, suffix = template[:parts[0].start()], template[parts[-1].end():]

    def render_order(indices: list[int]) -> str:
        body = "".join(keys[k] + sep for k, sep in zip(indices, separators))
        rendered = fix_prepositions(prefix + body + suffix)
        if order_parts is not None and rendered == prefix + body + suffix:
            ends: list[int] = []
            offset = len(prefix)
            for k, sep in zip(indices, separators):
                offset += len(keys[k])
                ends.append(offset)
                offset += len(sep)
            order_parts.append((rendered, tuple(ends[:-1])))
        return rendered

    variants = [render_order(initial)]
    while len(variants) < count:
        if order != initial:
            variants.append(render_order(order))
            if len(variants) == count:
                break
        pivot = len(order) - 2
        while pivot >= 0 and order[pivot] >= order[pivot + 1]:
            pivot -= 1
        if pivot < 0:
            break
        swap = len(order) - 1
        while order[swap] <= order[pivot]:
            swap -= 1
        order[pivot], order[swap] = order[swap], order[pivot]
        order[pivot + 1:] = reversed(order[pivot + 1:])
    return variants


def plan_target(
    geo: dict,
    index: int,
    name_pattern: str,
    username_pattern: str | None = None,
) -> tuple[str | None, str | None]:
    """Детерминированно спланировать (name, username) для одного гео.

    name_pattern/username_pattern могут быть ПУЛОМ (несколько шаблонов) — на город
    выбирается один по стабильному сид-хешу (city_slug+index). Случайные токены
    тоже сидятся → одинаковый вход даёт одинаковый выход (preview == запуск).
    """
    geo_i = {**geo, "index": index}
    city_slug = (
        geo.get("city_slug")
        or slugify(geo.get("city", ""))
        or geo.get("scope_slug")
        or slugify(geo.get("scope", ""))
        or "x"
    )

    name_tpl = _pick_geo_pattern(name_pattern, city_slug=city_slug, index=index, kind="name")
    name = (render_pattern(name_tpl, geo_i, _seeded_rng(city_slug, index, "name")) or None
            if name_tpl else None)

    user_tpl = _pick_geo_pattern(username_pattern or "", city_slug=city_slug, index=index, kind="user")
    username = (slugify(render_pattern(user_tpl, geo_i, _seeded_rng(city_slug, index, "user"))) or None
                if user_tpl else None)

    return name, username


def assign_accounts_by_geo(
    target_countries: list[str | None],
    account_ids: list[int],
    account_geo: dict[int, str] | None,
) -> list[int | None]:
    """Привязать к каждой цели аккаунт, ПРЕДПОЧТИТЕЛЬНО из её страны.

    Для цели со страной ISO2 берём аккаунт, чей прокси в той же стране
    (round-robin внутри страны, чтобы не грузить один аккаунт). Если аккаунтов
    этой страны нет — глобальный round-robin по всем (прежнее поведение). Так
    бот/канал под страну X создаётся с аккаунта из страны X, когда такой есть.

    ЧИСТАЯ функция (без сети/БД): привязка детерминирована и тестируема.
    account_geo пуст/None → везде глобальный round-robin, как раньше.
    """
    n = len(account_ids)
    account_geo = account_geo or {}
    by_cc: dict[str, list[int]] = {}
    for aid in account_ids:
        cc = (account_geo.get(aid) or "").strip().upper()
        if cc:
            by_cc.setdefault(cc, []).append(aid)
    geo_rr: dict[str, int] = {}
    glob = 0
    out: list[int | None] = []
    for tc in target_countries:
        cc = (tc or "").strip().upper()
        pool_cc = by_cc.get(cc) if cc else None
        if pool_cc:
            j = geo_rr.get(cc, 0)
            out.append(pool_cc[j % len(pool_cc)])
            geo_rr[cc] = j + 1
        elif n:
            out.append(account_ids[glob % n])
            glob += 1
        else:
            out.append(None)
    return out


def fit_username(raw: str | None, *, bot: bool, taken: set[str],
                 compact_bot_suffix: bool = False, numbered: bool = True) -> str | None:
    """Привести планируемый username к правилам Telegram и сделать его
    уникальным в плане. `taken` пополняется.

    ЗАЧЕМ. Гео-сеть планировала username как `slugify(шаблон)[:32]` и ничем
    не проверяла: короткий слаг («msk»), слаг с цифры, хвост «_» после
    обрезки, «…_bot» длиннее 32 у бота (исполнитель дописывает «_bot» сам) и,
    главное, ОДИН И ТОТ ЖЕ username у нескольких городов, когда шаблон без
    {{CITY_SLUG}}. Каждая такая цель тратила на создании лишний запрос к
    Telegram (отказ «занят/недопустим», потом перебор вариантов) — а лишние
    запросы при массовом создании каналов и есть то, за что дают флуд.
    Планировщик фабрики (`infra_generator`) уникальность держал аллокатором;
    гео-сеть — нет.
    """
    if not raw:
        return None
    slug = slugify(raw)
    base = (normalize_username(raw) or normalize_username("tg_" + slug)
            or normalize_username(f"tg_{slug}_ch"))
    if not base:
        return None
    if bot:
        base = base[:-3].rstrip("_") if base.endswith("bot") else base
        base = base or "geo"

    def _make(suffix: str = "") -> str:
        tail = suffix + (("bot" if compact_bot_suffix else "_bot") if bot else "")
        return base[:32 - len(tail)].rstrip("_") + tail

    cand = _make()
    n = 1
    while (not is_valid_username(cand) or cand in taken) and numbered and n < 999:
        n += 1
        cand = _make(f"_{n}")
    if not is_valid_username(cand) or cand in taken:
        return None
    taken.add(cand)
    return cand


# Потолок ресурсов на один город/ключ. Общее число целей (города × per_city)
# дополнительно ограничивает вызывающий (MAX_GEO_TARGETS).
MAX_PER_CITY = 50


def build_targets(
    geo_list: list[dict],
    asset_type: str,
    name_pattern: str,
    username_pattern: str | None,
    account_ids: list[int],
    account_geo: dict[int, str] | None = None,
    per_city: int = 1,
    seo_permute: bool = False,
    description: str = "",
    short_description: str = "",
    avatar_style: str | None = None,
    username_exact: bool = False,
    username_alternatives: dict[str, list[str]] | None = None,
    compact_bot_suffix: bool | None = None,
    existing_slots: dict[int, dict] | None = None,
) -> list[dict]:
    """Build list of target dicts for insertion into global_presence_targets.

    name_pattern/username_pattern могут быть пулом шаблонов (см. plan_target) —
    вариант выбирается детерминированно на город, чтобы предпросмотр совпадал.
    account_geo (id аккаунта → ISO2 страна прокси) включает ГЕО-привязку: цель
    под страну X получает аккаунт из страны X, когда такой есть (см.
    assign_accounts_by_geo); иначе — прежний глобальный round-robin.

    per_city — сколько ресурсов на КАЖДЫЙ город (раньше всегда 1).
    seo_permute — менять порядок ключей в названии и шаблоне адреса,
    сохраняя подстановки географии целиком, а разделители на своих местах.
    Детерминировано, число ресурсов не меняется.
    """
    try:
        per_city = int(per_city or 1)
    except (TypeError, ValueError):
        per_city = 1
    per_city = max(1, min(per_city, MAX_PER_CITY))
    bot = (asset_type == "bot")
    compact = seo_permute if compact_bot_suffix is None else compact_bot_suffix
    bot_suffix = ("bot" if compact else "_bot") if bot else ""
    selected = existing_slots or {}
    _taken = {str(row["planned_username"]).lower() for row in selected.values()
              if row.get("planned_username")}
    new_indices = [i for i in range(len(geo_list) * per_city) if i not in selected]
    exact = None
    if username_exact:
        from services.strict_username_format import exact_username_plan

        exact_names = exact_username_plan(username_pattern or "", (
            {"CITY_SLUG": render_pattern("{{CITY_SLUG}}", geo),
             "COUNTRY_CODE": str(geo.get("country_code") or ""),
             "INDEX": i * per_city + j + 1}
            for i, geo in enumerate(geo_list) for j in range(per_city)
            if i * per_city + j not in selected
        ), for_bot=bot)
        if any(name.lower() in _taken for name in exact_names):
            raise UsernameFormatError("existing_collision", "Точный @ уже занят одним из добавленных каналов")
        exact = dict(zip(new_indices, exact_names))
        username_pattern = None

    # Описание на КАЖДУЮ цель: у ботов — короткое, у каналов/групп — полное.
    # Шаблон рендерится per-target (спинтакс {{A|B}} + плейсхолдеры), поэтому в
    # сети описания разные, а не одно на всех. Раньше мини-апп-путь описание
    # вообще не клал в planned_about — исполнитель ставил дженерик-заглушку.
    desc_tpl = ((short_description if bot else description) or "").strip()

    # Аккаунт — на КАЖДУЮ цель (город × вариант), а не на город: иначе все
    # ресурсы одного города создавались бы с одного аккаунта (риск при массовом
    # создании). Разворачиваем страны целей в том же порядке, что и цели ниже.
    expanded_cc = [(geo_list[i // per_city].get("country_code") or "") for i in new_indices]
    _acc_for_target = dict(zip(new_indices, assign_accounts_by_geo(expanded_cc, account_ids, account_geo)))

    targets: list[dict] = []
    ordered_rows: list[tuple[int, str | None, list[Order]]] = []
    ordered = seo_permute and bool(username_pattern) and exact is None
    t_index = 0

    for i, geo in enumerate(geo_list):
        city_slug = (
            geo.get("city_slug")
            or slugify(geo.get("city", ""))
            or geo.get("scope_slug")
            or slugify(geo.get("scope", ""))
            or "x"
        )
        name_variants: list[str] = []
        uname_variants: list[str] = []
        orders: list[Order] | None = [] if ordered else None
        if seo_permute:
            name_tpl = _pick_geo_pattern(name_pattern, city_slug=city_slug, index=i + 1, kind="name")
            user_tpl = _pick_geo_pattern(username_pattern or "", city_slug=city_slug, index=i + 1, kind="user")
            geo_i = {**geo, "index": i + 1}
            if user_tpl:
                # A trailing bot suffix is a Telegram constraint, not a keyword.
                address_tpl = user_tpl.lstrip("@")
                if bot:
                    address_tpl = re.sub(r"_?bot$", "", address_tpl, flags=re.IGNORECASE)
                uname_variants = _keyword_variants(
                    address_tpl, geo_i, max(24, per_city) if ordered else per_city,
                    _seeded_rng(city_slug, i + 1, "user"), order_parts=orders)
            if name_tpl:
                name_variants = _keyword_variants(
                    name_tpl, geo_i, per_city, _seeded_rng(city_slug, i + 1, "name"))

        for j in range(per_city):
            if t_index in selected:
                targets.append(selected[t_index])
                t_index += 1
                continue
            if seo_permute:
                planned_name = (name_variants[j % len(name_variants)] or None) if name_variants else None
                if planned_name and j >= len(name_variants):
                    planned_name = f"{planned_name} №{j + 1}"
                raw_username = slugify(uname_variants[j % len(uname_variants)]) if uname_variants else None
            else:
                # Без перестановки — повтор по сквозному индексу: {{INDEX}} и
                # пулы шаблонов дают разные имена, при одиночном шаблоне без
                # {{INDEX}} имена совпадут (это осознанный выбор владельца).
                planned_name, raw_username = plan_target(
                    geo, t_index + 1, name_pattern, username_pattern)
            if ordered:
                ordered_rows.append((t_index, raw_username, orders or []))
            planned_username = exact[t_index] if exact is not None else (
                None if ordered else fit_username(raw_username, bot=bot, taken=_taken,
                                                  compact_bot_suffix=compact)
            )
            selected_account_id = _acc_for_target[t_index]

            # Описание цели: рендерим шаблон с сидом от (city, индекс) → разные
            # описания у ресурсов, детерминированно (предпросмотр == запуск).
            planned_about = None
            if desc_tpl:
                geo_i = {**geo, "index": t_index + 1}
                # render_text = плейсхолдеры + канонический спинтакс {A|B}
                # (единый движок проекта), с сидом → предпросмотр == запуск.
                from services.infra_generator import render_text
                rendered = render_text(
                    desc_tpl, geo_i, _seeded_rng(city_slug, t_index, "about"))
                planned_about = (rendered or "").strip()[:255] or None
            # Аватар: сид от (city, индекс) — у каждого ресурса свой сгенерированный
            # аватар (исполнитель уже умеет avatar_seed/avatar_style). Раньше
            # мини-апп-путь seed не клал, и гео-ресурсы шли без аватара.
            avatar_seed = _seed_int(city_slug, t_index, "avatar") % (2**31)
            t_index += 1

            targets.append(
                {
                    "country": geo.get("country") or None,
                    "country_code": geo.get("country_code") or None,
                    "region": geo.get("region") or None,
                    "city": geo.get("city") or None,
                    "city_slug": geo.get("city_slug")
                    or slugify(geo.get("city", ""))
                    or None,
                    "language": geo.get("language") or None,
                    "timezone": geo.get("timezone") or None,
                    "asset_type": asset_type,
                    "planned_name": planned_name,
                    "planned_username": planned_username,
                    "planned_about": planned_about,
                    "avatar_seed": avatar_seed,
                    "avatar_style": avatar_style,
                    "selected_account_id": selected_account_id,
                }
            )

    if ordered:
        # Reserve each row's preferred clean address first; an earlier duplicate
        # must not steal a later city's preferred spelling or cause numbering.
        from collections.abc import Iterator
        def clean(raw: str | None) -> str | None:
            return fit_username(raw, bot=bot, taken=_taken,
                                compact_bot_suffix=compact, numbered=False)

        remaining = []
        for index, raw, orders in ordered_rows:
            chosen = clean(raw)
            if chosen:
                targets[index]["planned_username"] = chosen
            else:
                remaining.append((index, raw, orders))

        variants_needed = []
        for index, raw, orders in remaining:
            chosen = next((picked for word, _ in orders if (picked := clean(word))), None)
            if chosen:
                targets[index]["planned_username"] = chosen
            else:
                variants_needed.append((index, raw, orders))

        streams: dict[tuple[Order, ...], Iterator[str]] = {}
        for index, raw, orders in variants_needed:
            key = tuple(orders or ([(raw, ())] if raw else []))
            if key not in streams:
                streams[key] = single_character_candidates(key, suffix=bot_suffix)
            for candidate in streams[key]:
                if candidate not in _taken and is_valid_username(candidate):
                    _taken.add(candidate)
                    targets[index]["planned_username"] = candidate
                    break
        missing = sum(not targets[index]["planned_username"] for index, _, _ in ordered_rows)
        if missing:
            raise UsernameFormatError(
                "ordered_exhausted",
                f"Для {missing} из {len(targets)} ресурсов не хватает уникальных @ без "
                "лишних цифр. Добавьте {{CITY_SLUG}} в шаблон @ или уменьшите число ресурсов.",
            )

    if username_alternatives is not None:
        primary_names = set(_taken)
        for index, raw, orders in ordered_rows:
            planned = targets[index]["planned_username"]
            if not orders:
                continue
            # Reserve disjoint retry candidates only after ALL primary addresses.
            available = [order for order in orders
                         if (base := slugify(order[0]) + bot_suffix) == planned
                         or base not in primary_names]
            own = next((order for order in available if slugify(order[0]) == raw), None)
            preferred = ([own] if own else []) + [order for order in available[:8] if order != own]
            if not preferred:
                # Every clean order may already be another row's primary.
                # The allocator still filters those addresses and can use a
                # free one-character variant of an original order.
                preferred = orders[:8]
            candidates = allocate_alternatives(planned, preferred, _taken, suffix=bot_suffix)
            if candidates:
                username_alternatives[planned] = candidates

    return targets


def derive_pattern_from_reference(reference: str, sample: str, placeholder: str = "{{CITY_NAME}}") -> str:
    """Унификация из референса: по образцу ('Новости Москва') и городу-образцу
    ('Москва') строит паттерн ('Новости {{CITY_NAME}}'), заменяя вхождение города
    на плейсхолдер. Регистронезависимо. Если город не найден в референсе — возвращает
    референс как есть (пользователь сам подставит плейсхолдер). Чистая функция."""
    import re as _re
    ref = (reference or "").strip()
    smp = (sample or "").strip()
    if not ref:
        return ""
    if not smp:
        return ref
    return _re.sub(_re.escape(smp), placeholder, ref, flags=_re.IGNORECASE)


def estimate_duration_minutes(n_targets: int, safe_mode: bool = True) -> int:
    """Estimate execution duration in minutes for safe pacing."""
    avg_delay = 67.5 if safe_mode else 30  # midpoint of 45-90s range
    cooldown_per_5 = 450 / 5  # 300-600s / 5 targets = 90s per target
    per_item = avg_delay + cooldown_per_5
    return int(n_targets * per_item / 60)
