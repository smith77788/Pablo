"""Тест цены в звёздах: видно, можно ли уже верить результату.

Экран «⭐ Звёзды» показывал строку вида «A:⭐50 CR12% · B:⭐100 CR8%» и кнопку
паузы. Два процента без третьего числа — достоверности — не говорят ничего:
при двадцати показах разница в четыре процента это шум, при тысяче — деньги.
Сам расчёт (хи-квадрат) в продукте есть, его делает stars_optimizer раз в
шесть часов, но показывался он только в Telegram-боте.

Теперь строка открывает карточку теста: сколько раз цена показана, сколько раз
купили, сколько принесла, и прямым текстом — хватает ли данных, случайна ли
разница, можно ли ставить цену основной. Итог подводится кнопкой, тест можно
удалить.

Отдельно держим порог показов: он один и тот же у движка и у экрана. Разойдясь,
экран обещал бы вывод раньше, чем движок его сделает.
"""
from __future__ import annotations

import os
import re
from tests.miniapp_source import api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
API = api_source()
OPT = open(os.path.join(ROOT, "services", "stars_optimizer.py"), encoding="utf-8").read()
SNAPSHOT = open(os.path.join(ROOT, "tests", "miniapp_routes_snapshot.txt"),
                encoding="utf-8").read()


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, f"функция {name} не найдена"
    i = HTML.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[i:j + 1]
    raise AssertionError(name)


def _code(body: str) -> str:
    """Код без ПЕРВОГО докстринга и без комментариев.

    Первая версия вырезала все строки с тройными кавычками — и съедала SQL,
    который в этом слое пишут ровно так. Проверка на захват строки по статусу
    покраснела на коде, где захват есть. Докстринг у функции один и стоит
    первым: этого достаточно, и SQL остаётся на месте.
    """
    lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith("#")]
    out, i = [], 0
    # Пропускаем объявление (оно может занимать несколько строк) и докстринг.
    while i < len(lines) and not lines[i].rstrip().endswith(":"):
        out.append(lines[i])
        i += 1
    if i < len(lines):
        out.append(lines[i])
        i += 1
    while i < len(lines) and not lines[i].strip():
        out.append(lines[i])
        i += 1
    if i < len(lines) and lines[i].lstrip().startswith('"""'):
        first = lines[i].strip()
        i += 1
        if not (first.endswith('"""') and len(first) > 3):
            while i < len(lines) and '"""' not in lines[i]:
                i += 1
            i += 1
    return "\n".join(out + lines[i:])

def _opt_fn(name: str) -> str:
    """Тело функции оптимизатора — по отступу, а не по следующему `async def`."""
    i = OPT.index(f"async def {name}(")
    m = re.search(r"\n(?=\S)", OPT[i:])
    return OPT[i:i + m.start()] if m else OPT[i:]


def _handler(name: str) -> str:
    i = API.index(f"async def {name}(request")
    j = API.index("\n    async def ", i + 10)
    return API[i:j]


def test_routes_exist():
    for r in ("GET /api/miniapp/stars/experiment/{exp_id}",
              "POST /api/miniapp/stars/experiment/{exp_id}/evaluate",
              "DELETE /api/miniapp/stars/experiment/{exp_id}"):
        assert r in SNAPSHOT, f"нет маршрута: {r}"


def test_detail_returns_the_verdict_not_just_counters():
    """В ответе карточки есть достоверность — откуда бы она ни считалась.

    Прежняя версия искала поля и `_chi_square_p` В ТЕЛЕ обработчика. Когда
    вывод переехал в одну дверь движка (`experiment_verdict`), обработчик стал
    пересылать её ответ целиком (`{**verdict}`), полей в его тексте не
    осталось — и мерка покраснела на правильном коде. Проверять надо поля
    ОТВЕТА: где их считают, дело второе.
    """
    h = _handler("stars_experiment_detail")
    m = re.search(r"=\s*await\s+_so\.(\w+)\(", h)
    assert m and m.group(1) == "experiment_verdict", (
        "карточка берёт вывод не общей дверью движка")
    assert "**verdict" in h, "ответ движка не пересылается целиком"
    door = _opt_fn("experiment_verdict")
    for key in ("p_value", "enough_data", "confident", "need_a", "need_b",
                "need_per_arm"):
        assert f'"{key}"' in door, f"в ответе нет поля {key} — верить проценту нельзя"
    assert "_chi_square_p" in door, "достоверность не считается"
    assert '"min_impressions"' in h, (
        "выпущенный экран читает min_impressions — ключ нельзя убирать молча")


def test_detail_is_read_only():
    """Открыть карточку — не значит закрыть тест: UPDATE только по кнопке."""
    h = _handler("stars_experiment_detail")
    assert "evaluate_experiment" not in h, (
        "просмотр карточки сохраняет вывод — тест закроется сам собой")


def test_every_handler_is_scoped_to_the_owner():
    i = API.index("async def _own_stars_exp")
    assert "owner_id=$2" in API[i:i + 400], "выборка теста не скоупится по владельцу"
    for name in ("stars_experiment_detail", "stars_experiment_evaluate"):
        assert "_own_stars_exp(uid, exp_id)" in _handler(name), (
            f"{name} не проверяет владельца — чужой тест по номеру")
    d = _handler("stars_experiment_delete")
    assert "owner_id=$2" in d, "удаление не скоупится по владельцу"


def test_threshold_lives_in_one_place_only():
    """Порог называет ОДИН файл — движок; слой API своего числа не знает.

    Прежняя версия требовала обратного: чтобы слой API импортировал порог и
    упоминал его «не менее четырёх раз». Это пинило способ, а не свойство, и
    после переноса расчёта в движок мерка краснела на коде, у которого второго
    источника правды нет ВООБЩЕ — то есть ровно на том, чего она добивалась.
    """
    assert "MIN_IMPRESSIONS_FOR_WINNER = 100" in OPT
    assert re.search(r"base_a >= MIN_IMPRESSIONS_FOR_WINNER", OPT), (
        "движок считает порог своим числом — разъедется с экраном")
    # В слое API порога нет: он приходит в ответе двери движка. Ищем ИМПОРТ и
    # прежний псевдоним, а не само имя: имя стоит в докстринге
    # `mini_app_stars.py`, который объясняет, почему порога здесь нет, — и
    # проверка на голое имя краснела бы на собственном объяснении.
    assert "import MIN_IMPRESSIONS_FOR_WINNER" not in API, (
        "порог снова импортирован в слой API — второй источник правды")
    assert "_STARS_MIN_IMPRESSIONS" not in API, "вернулся псевдоним порога"
    # По КОДУ обработчика, без докстринга и комментариев: в докстринге стоит
    # пример строки «B:⭐100 CR8%», и проверка по целому тексту краснела бы на
    # собственном примере.
    assert "100" not in _code(_handler("stars_experiment_detail")), (
        "порог вшит в карточку числом")


def _stars_list() -> str:
    """Экран списка тестов цены ЦЕЛИКОМ: загрузка и отрисовка строк.

    30.11.2026: список стал листаться (`LIMIT 20` без страниц рядом с плиткой
    «Всего тестов» прятал двадцать первый тест), и отрисовка строки уехала из
    `openStars` в `_starsExpsRender` — её зовёт и первая загрузка, и догрузка.
    Проверка, читавшая только `openStars`, ослепла на обе строки ниже, хотя в
    самом экране ничего не исчезло. Чиним мерку, а не экран."""
    return _fn("openStars") + "\n" + _fn("_starsExpsRender")


def test_list_row_opens_the_experiment():
    f = _stars_list()
    assert "openStarsExp(" in f, "строка теста ни на что не нажимается"


def test_screen_says_whether_the_result_can_be_trusted():
    f = _fn("openStarsExp")
    for phrase in ("Данных пока мало", "не случайна", "вровень"):
        assert phrase in f, f"экран не говорит «{phrase}» — вывод непонятен"
    assert "need_a" in f and "need_b" in f, "не сказано, сколько показов не хватает"


def test_screen_has_no_bare_abbreviations():
    """«CR12%» владельцу ничего не говорит — нужны слова."""
    f = _stars_list()
    assert "CR${" not in f and "CR$" not in f, "вернулась аббревиатура CR"
    assert "покупают" in f, "процент покупок не назван по-русски"


def test_destructive_actions_ask_first():
    assert "askConfirm(" in _fn("evaluateStarsExp"), (
        "итог подводится без подтверждения — тест закроется случайным тапом")
    assert "confirmDelete(" in _fn("deleteStarsExp"), "удаление без подтверждения"


def test_post_bodies_and_methods_are_correct():
    assert "method:'POST'" in _fn("evaluateStarsExp")
    assert "method:'DELETE'" in _fn("deleteStarsExp")


def test_content_type_labels_are_defined():
    assert "const STARS_CTYPE_RU" in HTML, (
        "подписи типа контента не объявлены — экран упадёт на ReferenceError")
    for key in ("message:", "media:", "subscription:", "gift:"):
        i = HTML.index("const STARS_CTYPE_RU")
        assert key in HTML[i:i + 300], f"нет подписи для {key}"


def test_empty_state_offers_the_action():
    f = _fn("openStars")
    i = f.index("Тестов цены ещё не было")
    assert "openStarsExpModal()" in f[i:i + 400], (
        "пустой экран не предлагает создать тест")

def test_screen_counts_people_when_the_journal_has_them():
    """Экран печатает ЛЮДЕЙ, а не показы, и называет основание вывода.

    Повторные заходы одного человека давали ветке несколько «испытаний».
    Сервер теперь отдаёт `basis`, `people_*`, `buyers_*`, `stars_*`; экран
    обязан их читать, иначе честный счёт останется в ответе ручки.
    """
    f = _fn("openStarsExp")
    assert "v.basis" in f, "экран не смотрит, на чём стоит вывод"
    for key in ("'people_'", "'buyers_'", "'stars_'"):
        assert key in f, f"числа по людям ({key}) на экран не доходят"
    assert "Увидели" in f and "человек" in f, "счёт по людям не назван словами"
    assert "старше журнала" in f, (
        "откат на показы не объяснён — владелец не поймёт, что считалось")


def test_the_arm_row_prints_people_not_views():
    """Стенд: та же строка варианта, запущенная на заведомых числах.

    Проверка по тексту сказала бы только, что ключи упомянуты. Здесь строка
    собирается настоящим кодом экрана: при `basis='people'` в ней обязаны
    стоять ЛЮДИ (20), а не показы (400).
    """
    import json
    import subprocess

    f = _fn("openStarsExp")
    i = f.index("const byPeople")
    j = f.index("};", f.index("const arm ="))
    code = f[i:j + 2]
    # Шаблон собирается заменой, а не %-форматированием: в самом стенде есть
    # `n%100` для русского склонения, и `%` сломал бы формат.
    vp = json.dumps({"basis": "people", "people_a": 20, "buyers_a": 4,
                     "stars_a": 200, "cr_a": 0.2})
    vv = json.dumps({"basis": "views", "cr_a": 0.2})
    ee = json.dumps({"impressions_a": 400, "conversions_a": 80, "revenue_a": 999})
    stand = """
      const num = n => String(n);
      const plural = (n,a,b,c) => (n%10===1&&n%100!==11)?a:((n%10>=2&&n%10<=4&&(n%100<10||n%100>=20))?b:c);
      const pct = x => (x*100).toFixed(1).replace('.',',')+'%';
      function render(v, e) {
      __ARM__
      return arm('a', 50, false);
      }
      console.log(JSON.stringify([render(__VP__, __EE__), render(__VV__, __EE__)]));
    """.replace("__ARM__", code).replace("__VP__", vp).replace("__VV__", vv
    ).replace("__EE__", ee)
    out = subprocess.run(["node", "-e", stand], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    people, views = json.loads(out.stdout)
    assert "Увидели 20 человек" in people, people
    assert "купили 4" in people and "400" not in people, (
        f"в счёте по людям остались показы: {people}")
    assert "200" in people, "принесённые звёзды берутся не из журнала по людям"
    assert "Показана 400 раз" in views, views
    assert "купили 80" in views and "999" in views, views
