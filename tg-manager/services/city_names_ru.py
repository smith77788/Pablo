"""Русские названия городов Гео-сети и их падежи. ЧИСТЫЙ модуль, без базы.

ЗАЧЕМ. Пресеты Гео-сети (services/geo_data.py) хранят город английским экзонимом
(«Warsaw»), а магазин владельца говорит с покупателями по-русски: «Магазин · Warsaw»
и «доставка по Warsaw» в копии точки выглядят как ошибка. Здесь — русское имя для
каждого города пресетов и пять падежей, которые нужны текстам продавца:
«Варшава» (им.), «из Варшавы» (род.), «к Варшаве» (дат.), «в Варшаву» (вин.),
«в Варшаве» (предл.).

Падежи односложных имён строятся правилами русского склонения; составные и
неправильные имена (Ростов-на-Дону, Афины, Сумы) записаны целиком в _FORMS.
Владелец может поправить любое имя на экране сети — тогда падежи строятся от
его написания (services/geo_shop_network.py).
"""
from __future__ import annotations

import re

CASES = ("nom", "gen", "dat", "acc", "prep")

# slug пресета → русское имя. Ключи — city_slug из services/geo_data.py.
RU = {
    "abu_dhabi": "Абу-Даби", "accra": "Аккра", "addis_ababa": "Аддис-Абеба", "algiers": "Алжир",
    "almaty": "Алматы", "amman": "Амман", "amsterdam": "Амстердам", "andorra_la_vella": "Андорра-ла-Велья",
    "ankara": "Анкара", "astana": "Астана", "asuncion": "Асунсьон", "athens": "Афины",
    "baghdad": "Багдад", "baku": "Баку", "bangkok": "Бангкок", "baranovichi": "Барановичи",
    "barnaul": "Барнаул", "basel": "Базель", "beijing": "Пекин", "beirut": "Бейрут",
    "belgrade": "Белград", "berlin": "Берлин", "bern": "Берн", "bobruisk": "Бобруйск",
    "bogota": "Богота", "brasilia": "Бразилиа", "bratislava": "Братислава", "bremen": "Бремен",
    "brest": "Брест", "brussels": "Брюссель", "bucharest": "Бухарест", "budapest": "Будапешт",
    "buenos_aires": "Буэнос-Айрес", "cairo": "Каир", "cali": "Кали", "canberra": "Канберра",
    "caracas": "Каракас", "casablanca": "Касабланка", "chelyabinsk": "Челябинск",
    "cherkasy": "Черкассы", "chernihiv": "Чернигов", "chernivtsi": "Черновцы", "chicago": "Чикаго",
    "chisinau": "Кишинёв", "cologne": "Кёльн", "colombo": "Коломбо", "copenhagen": "Копенгаген",
    "cordoba": "Кордова", "damascus": "Дамаск", "dhaka": "Дакка", "dnipro": "Днепр",
    "donetsk": "Донецк", "dortmund": "Дортмунд", "dubai": "Дубай", "dublin": "Дублин",
    "dusseldorf": "Дюссельдорф", "fortaleza": "Форталеза", "frankfurt": "Франкфурт",
    "geneva": "Женева", "gomel": "Гомель", "graz": "Грац", "grodno": "Гродно",
    "guadalajara": "Гвадалахара", "hamburg": "Гамбург", "hanoi": "Ханой", "havana": "Гавана",
    "helsinki": "Хельсинки", "hong_kong": "Гонконг", "innsbruck": "Инсбрук", "irkutsk": "Иркутск",
    "islamabad": "Исламабад", "istanbul": "Стамбул", "ivano_frankivsk": "Ивано-Франковск",
    "izhevsk": "Ижевск", "jakarta": "Джакарта", "jerusalem": "Иерусалим",
    "johannesburg": "Йоханнесбург", "kabul": "Кабул", "kathmandu": "Катманду", "kazan": "Казань",
    "kemerovo": "Кемерово", "khabarovsk": "Хабаровск", "kharkiv": "Харьков",
    "khmelnytskyi": "Хмельницкий", "kinshasa": "Киншаса", "krasnodar": "Краснодар",
    "krasnoyarsk": "Красноярск", "kryvyi_rih": "Кривой Рог", "kuala_lumpur": "Куала-Лумпур",
    "kyiv": "Киев", "la_paz": "Ла-Пас", "lagos": "Лагос", "lausanne": "Лозанна", "leipzig": "Лейпциг",
    "lima": "Лима", "linz": "Линц", "lisbon": "Лиссабон", "ljubljana": "Любляна", "london": "Лондон",
    "los_angeles": "Лос-Анджелес", "luhansk": "Луганск", "lutsk": "Луцк", "luxembourg": "Люксембург",
    "lviv": "Львов", "madrid": "Мадрид", "makhachkala": "Махачкала", "manila": "Манила",
    "mariupol": "Мариуполь", "medellin": "Медельин", "mexico_city": "Мехико", "milan": "Милан",
    "minsk": "Минск", "mogilev": "Могилёв", "monaco": "Монако", "monterrey": "Монтеррей",
    "montevideo": "Монтевидео", "moscow": "Москва", "mumbai": "Мумбаи", "munich": "Мюнхен",
    "mykolaiv": "Николаев", "nairobi": "Найроби", "new_delhi": "Нью-Дели", "new_york": "Нью-Йорк",
    "nicosia": "Никосия", "nizhny_novgorod": "Нижний Новгород", "novosibirsk": "Новосибирск",
    "odessa": "Одесса", "omsk": "Омск", "orenburg": "Оренбург", "orsha": "Орша", "oslo": "Осло",
    "ottawa": "Оттава", "panama_city": "Панама", "paris": "Париж", "perm": "Пермь", "pinsk": "Пинск",
    "podgorica": "Подгорица", "poltava": "Полтава", "prague": "Прага", "pristina": "Приштина",
    "quito": "Кито", "reykjavik": "Рейкьявик", "riga": "Рига", "rio_de_janeiro": "Рио-де-Жанейро",
    "rivne": "Ровно", "riyadh": "Эр-Рияд", "rome": "Рим", "rosario": "Росарио",
    "rostov_on_don": "Ростов-на-Дону", "saint_petersburg": "Санкт-Петербург",
    "salvador": "Сальвадор", "salzburg": "Зальцбург", "samara": "Самара", "san_jose": "Сан-Хосе",
    "san_marino": "Сан-Марино", "santiago": "Сантьяго", "santo_domingo": "Санто-Доминго",
    "sao_paulo": "Сан-Паулу", "sarajevo": "Сараево", "saratov": "Саратов", "seoul": "Сеул",
    "shanghai": "Шанхай", "simferopol": "Симферополь", "singapore": "Сингапур", "skopje": "Скопье",
    "sochi": "Сочи", "sofia": "София", "stockholm": "Стокгольм", "stuttgart": "Штутгарт",
    "sumy": "Сумы", "sydney": "Сидней", "taipei": "Тайбэй", "tallinn": "Таллин", "tashkent": "Ташкент",
    "tbilisi": "Тбилиси", "tehran": "Тегеран", "tel_aviv": "Тель-Авив", "ternopil": "Тернополь",
    "tirana": "Тирана", "tokyo": "Токио", "tolyatti": "Тольятти", "tomsk": "Томск",
    "toronto": "Торонто", "tunis": "Тунис", "tyumen": "Тюмень", "ufa": "Уфа", "uzhhorod": "Ужгород",
    "vaduz": "Вадуц", "valletta": "Валлетта", "vienna": "Вена", "vilnius": "Вильнюс",
    "vinnytsia": "Винница", "vitebsk": "Витебск", "vladivostok": "Владивосток",
    "volgograd": "Волгоград", "voronezh": "Воронеж", "warsaw": "Варшава",
    "washington_dc": "Вашингтон", "wellington": "Веллингтон", "yaroslavl": "Ярославль",
    "yekaterinburg": "Екатеринбург", "yerevan": "Ереван", "zagreb": "Загреб",
    "zaporizhzhia": "Запорожье", "zhytomyr": "Житомир", "zurich": "Цюрих",
}

# Имена, которые правилами не склонить: составные, множественное число, прилагательные.
# Порядок: им., род., дат., вин., предл.
_FORMS = {
    "Аддис-Абеба": ("Аддис-Абеба", "Аддис-Абебы", "Аддис-Абебе", "Аддис-Абебу", "Аддис-Абебе"),
    "Афины": ("Афины", "Афин", "Афинам", "Афины", "Афинах"),
    "Барановичи": ("Барановичи", "Барановичей", "Барановичам", "Барановичи", "Барановичах"),
    "Буэнос-Айрес": ("Буэнос-Айрес", "Буэнос-Айреса", "Буэнос-Айресу", "Буэнос-Айрес", "Буэнос-Айресе"),
    "Черкассы": ("Черкассы", "Черкасс", "Черкассам", "Черкассы", "Черкассах"),
    "Черновцы": ("Черновцы", "Черновцов", "Черновцам", "Черновцы", "Черновцах"),
    "Сумы": ("Сумы", "Сум", "Сумам", "Сумы", "Сумах"),
    "Ивано-Франковск": ("Ивано-Франковск", "Ивано-Франковска", "Ивано-Франковску", "Ивано-Франковск",
                        "Ивано-Франковске"),
    "Хмельницкий": ("Хмельницкий", "Хмельницкого", "Хмельницкому", "Хмельницкий", "Хмельницком"),
    "Кривой Рог": ("Кривой Рог", "Кривого Рога", "Кривому Рогу", "Кривой Рог", "Кривом Роге"),
    "Куала-Лумпур": ("Куала-Лумпур", "Куала-Лумпура", "Куала-Лумпуру", "Куала-Лумпур", "Куала-Лумпуре"),
    "Ла-Пас": ("Ла-Пас", "Ла-Паса", "Ла-Пасу", "Ла-Пас", "Ла-Пасе"),
    "Лос-Анджелес": ("Лос-Анджелес", "Лос-Анджелеса", "Лос-Анджелесу", "Лос-Анджелес", "Лос-Анджелесе"),
    "Нижний Новгород": ("Нижний Новгород", "Нижнего Новгорода", "Нижнему Новгороду", "Нижний Новгород",
                        "Нижнем Новгороде"),
    "Нью-Йорк": ("Нью-Йорк", "Нью-Йорка", "Нью-Йорку", "Нью-Йорк", "Нью-Йорке"),
    "Эр-Рияд": ("Эр-Рияд", "Эр-Рияда", "Эр-Рияду", "Эр-Рияд", "Эр-Рияде"),
    "Ростов-на-Дону": ("Ростов-на-Дону", "Ростова-на-Дону", "Ростову-на-Дону", "Ростов-на-Дону",
                       "Ростове-на-Дону"),
    "Санкт-Петербург": ("Санкт-Петербург", "Санкт-Петербурга", "Санкт-Петербургу", "Санкт-Петербург",
                        "Санкт-Петербурге"),
    "Тель-Авив": ("Тель-Авив", "Тель-Авива", "Тель-Авиву", "Тель-Авив", "Тель-Авиве"),
    "Запорожье": ("Запорожье", "Запорожья", "Запорожью", "Запорожье", "Запорожье"),
    "Бразилиа": ("Бразилиа",) * 5,
}

_CYR = re.compile(r"^[А-Яа-яЁё]+$")
_HUSHING_VELAR = set("гкхжчшщ")


def _indeclinable(name: str) -> dict:
    return dict.fromkeys(CASES, name)


def forms(name: str) -> dict:
    """Пять падежей названия. Чего правило не знает — не склоняется (ничего не портит)."""
    name = (name or "").strip()
    if not name:
        return _indeclinable("")
    if name in _FORMS:
        return dict(zip(CASES, _FORMS[name]))
    if not _CYR.match(name):           # составное, латиница, цифры — как есть
        return _indeclinable(name)
    low = name.lower()
    last = low[-1]
    if last in "оеиуюыэё":
        return _indeclinable(name)
    if low.endswith("ия"):
        s = name[:-2]
        return dict(zip(CASES, (name, s + "ии", s + "ии", s + "ию", s + "ии")))
    if last == "я":
        s = name[:-1]
        return dict(zip(CASES, (name, s + "и", s + "е", s + "ю", s + "е")))
    if last == "а":
        s = name[:-1]
        gen = s + ("и" if s[-1:].lower() in _HUSHING_VELAR else "ы")
        return dict(zip(CASES, (name, gen, s + "е", s + "у", s + "е")))
    if last == "ь":
        s = name[:-1]
        if low.endswith("ль"):       # Брюссель, Тернополь, Ярославль — мужской род
            return dict(zip(CASES, (name, s + "я", s + "ю", name, s + "е")))
        return dict(zip(CASES, (name, s + "и", s + "и", name, s + "и")))  # Казань, Пермь
    if last == "й":
        s = name[:-1]
        return dict(zip(CASES, (name, s + "я", s + "ю", name, s + "е")))
    return dict(zip(CASES, (name, name + "а", name + "у", name, name + "е")))


def ru_name(city_slug: str, fallback: str = "") -> str:
    return RU.get((city_slug or "").strip().lower(), "") or (fallback or "").strip()


_PREP_DAT = {"к", "ко", "по"}
_PREP_ACC = {"в", "во", "на", "за", "через", "про"}


def localize(text: str | None, source: dict, target: dict) -> str | None:
    """Заменить в тексте все падежи города-образца падежами города-цели.

    Один и тот же вид слова бывает двумя падежами («Варшаве» — к кому? и где?;
    «Берлин» — кто? и куда?). Тогда падеж выбирается по предлогу перед словом:
    «к/по» — дательный, «в/на/за» перед формой, совпадающей с именительным, —
    винительный («в Берлин» → «в Вену»), иначе предложный или именительный.
    """
    if not text or not source.get("nom") or not target.get("nom"):
        return text
    by_form: dict[str, list[str]] = {}
    for case in CASES:
        f = (source.get(case) or "").strip()
        if f:
            by_form.setdefault(f.lower(), []).append(case)
    if not by_form:
        return text
    alts = sorted(by_form, key=len, reverse=True)
    rx = re.compile(r"(?<![\w-])(" + "|".join(re.escape(a) for a in alts) + r")(?![\w-])",
                    re.IGNORECASE)

    def pick(m: re.Match) -> str:
        cases = by_form[m.group(1).lower()]
        case = cases[0]
        if len(cases) > 1:
            before = re.findall(r"[\wЁё]+", text[max(0, m.start() - 12):m.start()])
            prev = before[-1].lower() if before else ""
            if "dat" in cases and prev in _PREP_DAT:
                case = "dat"
            elif "acc" in cases and prev in _PREP_ACC:
                case = "acc"
            elif "prep" in cases:
                case = "prep"
            elif "nom" in cases:
                case = "nom"
        return target.get(case) or target["nom"]

    return rx.sub(pick, text)
