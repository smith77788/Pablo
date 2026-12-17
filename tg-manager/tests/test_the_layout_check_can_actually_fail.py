"""Проверка вёрстки обязана уметь падать.

ЧТО СЛУЧИЛОСЬ. `deploy/scripts/render_miniapp.mjs` — единственный способ в этом
окружении увидеть мини-апп глазами, и он печатал строку `h-overflow: OK`.
Сравнивал он `document.documentElement.scrollWidth` с `window.innerWidth`, а в
этом приложении `html,body{overflow:hidden}` и `.screen{overflow-x:hidden}` —
значит scrollWidth НЕ МОЖЕТ превысить innerWidth никогда, ни на одном экране,
ни при какой вёрстке. Строка печаталась всегда и означала ровно ничего. Проверено
прямо: в показанный экран подставлялся элемент шириной 900px при окне 390 — старая
мерка его не видела.

Беда к тому же другой формы, чем мерили. Слишком широкое содержимое здесь не
прокручивается, а ОБРЕЗАЕТСЯ: владелец не видит правую часть кнопки или числа, и
горизонтальной полосы, по которой это можно было бы заметить, нет. Поэтому
честная мерка смотрит правый край самих элементов внутри показанного экрана, а
не ширину документа, и не считает за обрезку то, что лежит в прокручиваемой
полосе чипов (без этого исключения мерка давала шесть ложных находок).

ЧТО ДЕРЖИТ ЭТА ПРОВЕРКА. Браузер здесь не запускается: обход 114 экранов идёт
отдельным инструментом и занимает минуты. Но два свойства самого инструмента
проверяются статически и дёшево — потому что именно они и подвели:
1) решение об обрезке не принимается по scrollWidth;
2) инструмент на каждом запуске печатает САМОПРОВЕРКУ — подставляет заведомо
   широкий элемент и обязан его найти. Без этой строки «обрезки нет» снова
   станет ничем не подкреплённым обещанием.
3) список экранов строится из исходника и не обмелел;
4) обход называет ЗНАМЕНАТЕЛЬ — сколько экранов из разметки он показал. Без
   него «находок нет» не значит ничего: обход открывал только экраны с
   функцией без аргументов и молча пропускал треть приложения (111 из 185),
   а модальные окна — все семьдесят — не мерил вовсе;
5) у окон своя самопроверка. Корень мерки у них другой, и первая же проверка
   показала, что в окнах мерка СЛЕПА: подложка `.mbg` — flex-строка во весь
   экран и ужимает по ширине всё, что в неё положить. Корнем стал `.modal`.
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_HARNESS = ROOT / "deploy" / "scripts" / "render_miniapp.mjs"
_OPENERS = ROOT / "deploy" / "scripts" / "miniapp_screen_openers.py"


def _src() -> str:
    return _HARNESS.read_text(encoding="utf-8")


def test_the_verdict_is_not_taken_from_scroll_width():
    """Сравнение scrollWidth с innerWidth в этом приложении тождественно ложно."""
    src = _src()
    verdicts = re.findall(
        r"documentElement\.scrollWidth\s*>\s*window\.innerWidth", src)
    # Одно упоминание разрешено — в самопроверке, где ПОКАЗЫВАЕТСЯ, что прежняя
    # мерка заведомо обрезанный элемент не видит. Решение по нему не принимается.
    assert len(verdicts) <= 1, (
        "решение об обрезке снова принимается по scrollWidth — в этом "
        "приложении это сравнение тождественно ложно")
    for line in src.split("\n"):
        if "documentElement.scrollWidth" not in line:
            continue
        bare = line.strip()
        # Пояснения в комментариях упоминают прежнюю мерку по делу — она тут и
        # разобрана; проверяется только исполняемый код.
        if bare.startswith(("*", "//", "/*", "#")):
            continue
        assert "old" in line, (
            "scrollWidth используется не как показ слепоты прежней мерки: "
            + bare[:90])


def test_the_measure_looks_at_the_elements_right_edge():
    src = _src()
    assert "getBoundingClientRect" in src and "r.right > W" in src, (
        "мерка больше не смотрит правый край элементов — а обрезку видно "
        "только по нему")
    assert "overflowX" in src, (
        "исключение прокручиваемой полосы чипов пропало: вернутся шесть "
        "ложных находок")


def test_every_run_prints_its_own_self_check():
    src = _src()
    assert "самопроверка мерки" in src, (
        "инструмент перестал печатать самопроверку — «обрезки нет» снова "
        "станет обещанием, а не проверкой")
    assert "МЕРКА СЛЕПА" in src, (
        "ослепшая мерка больше не говорит об этом вслух")


def test_the_screen_list_is_built_from_the_source_and_did_not_shrink():
    out = subprocess.run([sys.executable, str(_OPENERS)], capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-400:]
    names = [n for n in out.stdout.split("\n") if n.strip()]
    assert len(names) >= 100, (
        f"список экранов обмелел до {len(names)} — скорее всего сломан разбор, "
        "а не приложение; прежний режим проверял пять вкладок, и возврат к "
        "этому числу надо замечать")
    assert len(set(names)) == len(names), "в списке повторы"
    calls = [n.split()[0] for n in names]
    assert "openSettings" in calls and "openDashboard" in calls


def test_every_opener_says_which_screen_it_opens():
    """Без имени экрана обход засчитывает чужую работу.

    `openSalesManager(1)` с подставленным id уходит прямо в редактор менеджера.
    Экран сменился — значит «открылось», попытка в зачёте, а `s-sales` остаётся
    непоказанным: числитель считает одно, знаменатель недосчитывается другого, и
    оба при этом выглядят правдоподобно. Имя экрана из собственного `push`
    открывашки закрывает эту щель и заодно даёт обходу повод попробовать вызов
    без аргументов, когда подставленный id увёл не туда.
    """
    out = subprocess.run([sys.executable, str(_OPENERS)], capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-400:]
    names = [n for n in out.stdout.split("\n") if n.strip()]
    named = [n for n in names if re.search(r"\ss-[\w-]+$", n)]
    # Знаменатель вслух: «все строки с именем экрана» ничего не значит, если
    # строк осталось три.
    assert len(names) >= 100 and len(named) >= len(names) - 5, (
        f"имя экрана несёт {len(named)} строк из {len(names)} — разбор `push` "
        "в теле открывашки сломан")


def test_a_foreign_screen_does_not_count_as_opened():
    src = _src()
    assert "shownId === want" in src and "now === want" in src, (
        "обход снова засчитывает любой появившийся экран, а не свой")


def test_the_seed_is_checked_for_having_worked():
    """Затравка состояния обязана кричать, когда перестала работать.

    Четыре экрана открываются только из состояния, которое оставляет предыдущий
    экран (выбранный бот, отмеченные подарки, загруженный список сегментов).
    Затравка его ставит. Переименуют переменную — экран молча выпадет из охвата
    обратно, а это ровно то молчание, против которого она и заведена.
    """
    src = _src()
    assert "const SEED = {" in src, "затравка состояния пропала"
    assert "ЗАТРАВКА НЕ СРАБОТАЛА" in src, (
        "сломанная затравка больше не говорит об этом вслух")
    assert re.search(r"seedDead\.length[\s\S]{0,400}?exitCode = 2", src), (
        "сломанная затравка не красит прогон")


def test_the_seed_check_is_not_wired_into_the_mute_list():
    """Оператор между `if` и `else` перевешивает `else` на себя.

    Проверено на себе: вставленная между ними строка про затравку собрала в
    список немых открывашек как раз те, что отработали. Падение проверки видно
    было бы только глазами по списку, которому веришь.
    """
    src = _src()
    assert re.search(
        r"if \(opened\) \{[^\n]*\}\n(?:\s*//[^\n]*\n)*\s*else if \(!probe\) mute\.push",
        src), "между `if (opened)` и его `else` что-то вклинилось"


def test_a_silent_opener_says_what_stayed_on_screen():
    src = _src()
    assert "${beforeId}→${shownId}" in src, (
        "«экран не сменился» без имён экранов одинаково звучит и когда "
        "открывашка ничего не сделала, и когда она открыла уже показанный экран")


def test_the_sweep_mode_exists_and_reports_its_findings():
    src = _src()
    assert "sweep" in src and "экранов проверено" in src
    assert "process.exitCode = 1" in src, (
        "обход с находками завершается успехом — находки останутся "
        "незамеченными в любом автоматическом запуске")


def test_the_sweep_says_how_much_of_the_app_it_saw():
    """«Находок нет» без знаменателя — это прежнее «h-overflow: OK»."""
    src = _src()
    assert "в разметке" in src and "не показано экранов" in src, (
        "обход перестал называть, сколько экранов он показал из скольких — "
        "и «находок нет» снова ничем не подкреплено")
    assert "querySelectorAll('.screen')" in src, (
        "знаменатель берётся не из разметки, а откуда-то ещё — такой "
        "знаменатель подгоняется под числитель")


def test_the_numerator_counts_only_screens_this_call_opened():
    """Упавшая открывашка оставляет на виду прежний экран — он не в зачёт."""
    src = _src()
    assert "beforeId" in src and "shownId !== beforeId" in src, (
        "обход снова засчитывает в охват экран, который был показан ДО "
        "вызова: числитель, считающий чужую работу своей, не лучше "
        "отсутствующего знаменателя (так «57 из 57» оказалось «45 из 57»)")
    assert "НЕ открывших свой экран" in src, (
        "обход перестал называть открывашки, которые ничего не открыли")


def test_the_sweep_opens_modals_and_tabs_too():
    src = _src()
    assert ".mbg" in src and "окон проверено" in src, (
        "модальные окна снова не мерятся — а их семьдесят, и ни одной "
        "находки оттуда прийти не может")
    assert "МЕРКА СЛЕПА В ОКНАХ" in src, (
        "у окон пропала своя самопроверка; первый же её запуск показал, что "
        "в окнах мерка была слепа")
    assert "'.mbg.show'" in src and "querySelector('.modal')" in src, (
        "корень мерки в окне снова подложка, а не само окно: подложка ужимает "
        "по ширине всё, что в неё положить, и обрезки в ней не бывает никогда")
    assert "вкладка" in src, "пять вкладок снова не проверяются"


def test_a_probe_call_cannot_invent_a_finding():
    """Экран детали зовётся с подставленным id — его падение не находка."""
    src = _src()
    assert "probe" in src, "пробные вызовы пропали — охват опять упадёт до 111"
    body = src[src.index("const problems = [];"):]
    # Не байтовым окном: между объявлением и этим `if` уже вставали и комментарии,
    # и соседний список находок. Важно одно — падение пробного вызова отсечено
    # РАНЬШЕ, чем в находки попадёт первая запись.
    assert body.index("if (!probe) {") < body.index("problems.push("), (
        "падение пробного вызова снова идёт в находки: отчёт утонет в шуме "
        "от подставленного id, а шумный отчёт закрывают списком исключений")


def test_the_sweep_can_also_run_on_empty_answers():
    """Толстые данные проверяют вёрстку; пустые — сказал ли экран хоть слово."""
    src = _src()
    assert "MINIAPP_EMPTY" in src and "НЕМОЙ ЭКРАН" in src, (
        "обход на пустых ответах пропал — а именно он нашёл два экрана, "
        "которые не говорили ни одного знака")
    assert "самопроверка мерки немоты" in src and "МЕРКА НЕМОТЫ СЛЕПА" in src, (
        "у мерки немоты пропала самопроверка: «немых экранов нет» без неё "
        "значит ровно столько же, сколько прежнее «h-overflow: OK»")
    assert "mu.len === 0" in src, (
        "порог немоты снова не ноль: на сорока знаках три находки из пяти "
        "были ложными — исправные пустые состояния и экран-форма")


def test_the_backend_can_be_made_to_fail_in_the_sweep():
    """Что видно владельцу, когда бэкенд отвечает ошибкой, — отдельный вопрос."""
    src = _src()
    assert "MINIAPP_FAIL" in src, (
        "режим «бэкенд отвечает пятисоткой» пропал — а немоту экрана при сбое "
        "иначе не проверить")
    assert "'/auth'" in src and "'/config'" in src, (
        "в режиме сбоя сломали и вход: тогда поверх всего встаёт окно входа, "
        "и проверяется оно одно, а не поведение экранов")


def test_machine_text_is_a_hint_and_never_a_finding():
    """Заглушка отдаёт одну форму на 1019 маршрутов — часть таких мест её."""
    src = _src()
    assert "МАШИННЫЙ ТЕКСТ" not in src, (
        "машинный текст снова в находках: проверено на деле — из пятнадцати "
        "мест четыре порождала сама заглушка (массив там, где бэкенд отдаёт "
        "число), и ложная находка тут дороже пропущенной")
    assert "ПОДСКАЗКА, не находка" in src and "hints.push" in src, (
        "подсказка про машинный текст пропала вовсе — а три настоящих места "
        "нашлись именно по ней")


def test_the_probe_tries_the_id_before_the_bare_call():
    """Порядок попыток важен в обе стороны — его легко перевернуть обратно."""
    src = _src()
    assert "[args, []]" in src, (
        "пробный вызов снова начинает без аргументов: тогда openOpDetail() "
        "«открывает» экран с заголовком «Операция #undefined», экран идёт в "
        "охват, а показали мы пустышку")
    assert "`keep`" in src or "keep`" in src, (
        "пропало объяснение, зачем вторая попытка без аргументов — у целого "
        "семейства открывашек единственный параметр это флаг догрузки, а не id")


def test_the_unshown_screens_are_listed_in_full():
    src = _src()
    assert "missed.join(' ')" in src, (
        "список непоказанных экранов снова обрезан — а он и есть то, что "
        "говорит, куда смотреть дальше")
def test_the_covered_measure_blames_only_bars_pinned_to_the_bottom():
    """Уехать под липкую шапку — не беда, а то, ради чего шапку делали липкой.

    Первая редакция мерки закрытого текста этого не различала и выдала находки
    на 106 экранах: при прокрутке в упор строки списка честно уходят под шапку,
    и прокрутка вверх их возвращает. Беда ровно одна — то, что не достаётся
    прокруткой ни в каком положении, то есть закрытое снизу в упоре.
    """
    src = _src()
    assert "const COVERED" in src, "мерка закрытого текста пропала"
    assert "pinnedBottom" in src and re.search(r"bottom > H / 2", src), (
        "мерка снова винит любой накрывающий элемент, в том числе шапку")
    assert "elementFromPoint" in src, (
        "ответ о закрытости берётся не попаданием точки — значит, не тем, что "
        "получает палец владельца")


def test_the_covered_measure_is_taken_at_the_end_of_the_scroll():
    """До упора под полосой лежит половина списка, и это нормально."""
    src = _src()
    i_scroll = src.find("SCROLL_END.toString()")
    i_cv = src.find("COVERED.toString()", i_scroll)
    assert i_scroll > 0 and i_cv > i_scroll, (
        "мерка закрытого текста снимается не в упоре прокрутки")


def test_the_covered_measure_proves_it_can_see():
    src = _src()
    assert "coveredSelfCheck" in src, "самопроверка мерки закрытого текста пропала"
    assert "МЕРКА ЗАКРЫТОГО ТЕКСТА СЛЕПА" in src, (
        "ослепшая мерка больше не говорит об этом вслух")
    assert re.search(r"cs\.caught[\s\S]{0,300}?exitCode = 2", src), (
        "ослепшая мерка не красит прогон")
    assert "const base = covered().n" in src and "const withLine" in src, (
        "самопроверка снова сравнивается не с тем фоном. Двух замеров мало: "
        "на 320 подопытное место само лежит под настоящей полосой, и строка "
        "там закрыта независимо от подопытной полосы — нужен замер со "
        "строкой, но без полосы")
    assert "restored" in src, (
        "самопроверка больше не требует, чтобы после снятия находок стало "
        "ровно столько же, сколько было")


def test_the_selection_bar_is_opened_the_way_the_owner_opens_it():
    """Полоса действий показывается только в режиме выбора — и показывать её
    руками через `display` значит померить состояние, в котором приложение не
    бывает."""
    src = _src()
    assert "sel-bar-link" in src and "all.click()" in src, (
        "проход с выделением больше не нажимает ту же ссылку, что владелец")
    assert not re.search(r"sel-?[Bb]ar[^\n]{0,80}style\.display", src), (
        "полосу действий снова показывают подменой стиля")
    assert "экранов, где удалось выделить строки" in src, (
        "у прохода с выделением пропал знаменатель — «закрытого при выделении "
        "нет» без него ничего не значит")
def test_the_selection_pass_covers_tabs_too():
    """Знаменатель поймал это раньше глаз: полос выделения три, сработала одна.

    Две другие живут на вкладках «Аккаунты» и «Боты», а проход стоял только в
    обходе открывашек, куда вкладки не заходят. Число «1 из 3» выглядело как
    число, а значило дырку.
    """
    src = _src()
    assert src.count("await coveredWithSelection()") >= 2, (
        "проход с выделением снова стоит только в одном месте обхода")
def test_the_scroll_box_is_found_by_fact_not_by_class():
    """Мерка закрытого текста имеет смысл только в упоре прокрутки.

    Ящик искался по классу `.sb`. На вкладках прокручивается не он, и
    присваивание `scrollTop` чужому элементу молча ничего не делает: список
    стоял в самом верху, а обычные строки, честно уходящие под нижнюю панель,
    шли в находки. Две находки из двух оказались ложными.
    """
    src = _src()
    assert "const SCROLL_END" in src, "доводка прокрутки до упора пропала"
    fn = src[src.index("const SCROLL_END"):src.index("\n};", src.index("const SCROLL_END"))]
    assert "scrollHeight - el.clientHeight" in fn, (
        "ящик для прокрутки снова ищется по классу, а не по факту")
    assert "overflowY" in fn, (
        "переполнение снова принимают за прокрутку: div.field на массовой "
        "публикации переполнен на семь пикселей при overflow:visible")
    assert "atEnd" in fn and "se.atEnd" in src, (
        "прокрутка больше не отчитывается, дошла ли она до конца")
    assert "прокрутка не дошла до конца" in src, (
        "«находок нет» и «мерить было негде» снова выглядят одинаково")


def test_the_selection_pass_counts_a_shown_bar_not_a_click():
    """Знаменатель, считающий попытки вместо результата, — то же враньё.

    «Экранов, где удалось выделить строки: 2» считал нажатия на ссылку «Все», а
    полоса показывается не от выделения, а от режима выбора, который включает
    отдельная кнопка. За все прогоны полоса не показалась ни разу.
    """
    src = _src()
    assert "toggle\\w*SelMode" in src, (
        "режим выбора снова включают по надписи кнопки, а не по имени"
        " обработчика: у каналов кнопка называется «Выбрать каналы», и"
        " знаменатель показывал 2 при трёх полосах")
    assert re.search(r"if \(!shown\) return null;", src), (
        "знаменатель снова считает нажатия, а не показанную полосу")
def test_the_machine_text_measure_proves_it_can_see():
    """Подсказок стало ноль — и с этой минуты «подсказок нет» ничего не значит.

    Мерка машинного текста может ослепнуть ровно тем же способом, каким ослепла
    мерка в окнах: корень не тот, текст не читается, список пуст и выглядит
    благополучно.
    """
    src = _src()
    assert "gibberishSelfCheck" in src, "самопроверка мерки машинного текста пропала"
    assert "МЕРКА МАШИННОГО ТЕКСТА СЛЕПА" in src, (
        "ослепшая мерка машинного текста больше не говорит об этом вслух")
    assert re.search(r"gs\.caught[\s\S]{0,200}?exitCode = 2", src), (
        "ослепшая мерка машинного текста не красит прогон")


def test_the_stub_follows_the_route_not_the_field_name():
    """Одно имя поля на разных адресах значит разное.

    `proxies` на `/transport` — число прокси, а на экране прокси — список
    записей; `accounts`/`channels`/`bots` на `/topology` — счётчики, а в
    списках — записи. Заглушка, раздающая форму по имени поля, печатала на этих
    экранах «[object Object]» — подсказку о беде, которой в приложении нет.
    Подсказка, которую нельзя закрыть, со временем перестаёт читаться целиком,
    и настоящая уходит вместе с ней.
    """
    src = _src()
    assert "'/transport'" in src and "o.proxies = " in src, (
        "заглушка снова отдаёт на /transport список вместо числа прокси")
    assert "'/topology'" in src and "o.accounts = " in src, (
        "заглушка снова отдаёт на /topology списки вместо счётчиков")


def test_the_english_regime_exists_and_answers_in_english():
    """Пятый режим: сервер отвечает ошибкой ПО-АНГЛИЙСКИ.

    Разметка мини-аппа по-русски — это держит отдельная проверка. А текст из
    ТЕЛА ОТВЕТА статический разбор увидеть не может: он приходит в рантайме.
    Единственное место, где видно, дошла ли английская фраза до экрана, —
    обход с таким ответом.
    """
    src = _src()
    assert "MINIAPP_FAIL_EN" in src, "режим английской ошибки пропал из обхода"
    assert "'fail-en'" in src, "режим не выбирается"
    m = re.search(r"const errBody[\s\S]{0,400}?;", src)
    assert m, "тело английской ошибки больше не задаётся"
    assert re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}\s+[A-Za-z]{3,}", m.group(0)), (
        "тело ошибки в режиме fail-en перестало быть английской фразой"
    )


def test_the_english_measure_reads_the_toast():
    """Тост лежит ВНЕ `.screen`, а это главное место текста ошибки.

    Первая редакция мерки читала только `.screen.show`, отчитывалась
    «английского нет» на 207 экранах и была при этом слепа именно к тосту.
    Вторая редакция тост взяла, но отбирала его по вычисленной прозрачности —
    а на `#toast` висит `transition:opacity .25s`, и сразу после добавления
    класса `show` прозрачность ещё ноль. Признак видимости тоста — его
    собственный класс.
    """
    src = _src()
    m = re.search(r"const ENGLISH = \(\) => \{[\s\S]*?\n\};", src)
    assert m, "мерка английского пропала"
    body = m.group(0)
    assert "getElementById('toast')" in body, (
        "мерка английского снова читает только экран — тост лежит вне него"
    )
    assert "classList.contains('show')" in body, (
        "видимость тоста снова определяется не его классом: по computed "
        "opacity он в переходе ещё прозрачный, и мерка слепнет"
    )


def test_the_english_self_check_plants_its_phrase_in_the_toast():
    """Самопроверка обязана доказывать оба корня, а не только экран."""
    src = _src()
    m = re.search(r"const es = await page\.evaluate\([\s\S]*?ENGLISH\.toString\(\)\);", src)
    assert m, "самопроверка мерки английского пропала"
    body = m.group(0)
    assert "getElementById('toast')" in body, (
        "самопроверка кладёт фразу только в экран — зелёная самопроверка "
        "тогда ничего не говорит про тост"
    )
    assert "inToast" in body, "результат по тосту не возвращается"
    assert re.search(r"if \(!es\.caught \|\| !es\.inToast", src), (
        "слепота к тосту больше не делает обход красным"
    )


def test_the_toast_branch_prints_its_denominator():
    """Тост живёт 5 секунд; «английского нет» без счётчика — про экран."""
    src = _src()
    assert "enToastSeen" in src, "счётчик экранов с висящим тостом пропал"
    assert "висел тост" in src, "знаменатель ветки тоста не печатается"
    assert re.search(r"if \(!enToastSeen\)[\s\S]{0,200}exitCode = 2", src), (
        "обход зелёный, даже если тост ни разу не попал в замер"
    )


def test_a_toast_is_not_counted_as_covering():
    """Тост накрывает по замыслу и уходит сам — это не «не достаётся»."""
    src = _src()
    m = re.search(r"const COVERED = \(\) => \{[\s\S]*?\n\};", src)
    assert m, "мерка закрытого текста пропала"
    assert "closest('#toast')" in m.group(0), (
        "тост снова считается накрытием: в режиме английской ошибки он висит "
        "почти постоянно и даёт находку на каждом экране"
    )


def _modal_pass() -> str:
    """Тело прохода по окнам: от `for (const id of modalIds)` до его конца."""
    src = _src()
    i = src.index("for (const id of modalIds) {")
    depth, j = 0, i
    while j < len(src):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    return src[i : j + 1]


def test_the_modal_pass_runs_more_than_the_clipping_measure():
    """Семьдесят одно окно мерили одной меркой из четырёх.

    Проход по окнам звал только `CLIPPED`. Машинный текст (`undefined`,
    `[object Object]`) и английская фраза в окне не мерились вовсе — а в окнах
    владелец вводит данные, и видит он их там ровно так же хорошо.
    """
    body = _modal_pass()
    assert "GIBBERISH.toString()" in body, (
        "в окнах снова не меряется машинный текст"
    )
    assert "ENGLISH.toString()" in body, "в окнах снова не меряется английский"


def test_a_page_error_while_opening_a_modal_is_not_dropped():
    """`live` в проходе по окнам обнулялся и больше никогда не читался."""
    body = _modal_pass()
    assert "live = []" in body, "сбор ошибок страницы по окну пропал"
    assert re.search(r"if \(live\.length\)[\s\S]{0,160}(report|problems)\.push", body), (
        "ошибка страницы при открытии окна снова теряется молча"
    )


def test_the_text_measures_prove_they_see_inside_a_modal():
    """Корень не тот — мерка молчит и выглядит зелёной. Проверено дважды."""
    src = _src()
    m = re.search(r"const tcm = await page\.evaluate\([\s\S]*?\]\);", src)
    assert m, "самопроверка мерок текста в окнах пропала"
    body = m.group(0)
    assert "GIBBERISH.toString()" in body and "ENGLISH.toString()" in body, (
        "самопроверка в окнах перестала доказывать обе мерки текста"
    )
    assert re.search(r"if \(!tcm\.gib \|\| !tcm\.en", src), (
        "слепота мерок текста в окнах больше не делает обход красным"
    )


def test_the_machine_text_measure_can_look_into_a_modal():
    src = _src()
    m = re.search(r"const GIBBERISH = \(\) => \{[\s\S]*?\n\};", src)
    assert m, "мерка машинного текста пропала"
    assert ".mbg.show" in m.group(0), (
        "мерка машинного текста снова смотрит только на экран — окна мимо"
    )


def _pass_body(head: str) -> str:
    """Тело цикла прохода: от открывающей скобки ТЕЛА до парной закрывающей.

    Счёт скобок нельзя начинать с начала строки `for`: в заголовке
    `for (const { name: fn, ... } of fns)` своя пара фигурных скобок, и счётчик
    закрывался на ней. Тело тогда оказывалось пустым, мерок в нём не было
    видно ни одной — и проверка на равенство наборов становилась
    непадающей. Поймано контролем: выключил мерку, а тест остался зелёным.
    Поэтому отсчёт идёт от скобки, которая открывает ТЕЛО, то есть от первой
    `{` после закрывающей `)` заголовка.
    """
    src = _src()
    i = src.index(head)
    close = src.index(")", src.index("(", i))
    while src[close] != "{":
        close = src.index("{", close)
    depth, j = 0, close
    while j < len(src):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    return src[close : j + 1]


_MEASURES = ("CLIPPED", "COVERED", "SCROLL_END", "GIBBERISH", "ENGLISH", "MUTE")

#: Мерка, которую проходы зовут ЧЕРЕЗ помощника, а не напрямую: в упор надо
#: въезжать дважды, и обёртка на то и заведена. Искать её по имени мерки
#: значит требовать от проходов именно прямого вызова.
_VIA_HELPER = {"SCROLL_END": "scrollToEnd()"}


def _calls(body: str, name: str) -> bool:
    return f"{name}.toString()" in body or _VIA_HELPER.get(name, "\0") in body


def test_the_screen_and_the_tab_pass_measure_the_same_things():
    """Вкладки — пять самых частых экранов, и мерок у них было три из шести.

    Проход по открывашкам мерил обрезку, закрытый текст, упор прокрутки,
    машинный текст, английский и немоту; проход по вкладкам — обрезку, ошибки
    страницы и полосу выделения. Разъехалось оттого, что код прохода
    скопирован. Равенство наборов и держит эту проверку, а не чью-то память.
    """
    opener = _pass_body("for (const { name: fn, args, want, probe } of fns) {")
    tabs = _pass_body("for (const t of ['home', 'accounts', 'bots', 'broadcasts', 'more']) {")
    # Знаменатель: если в проходе по экранам мерок не видно, значит сломан
    # разбор, а не код, — и «у вкладок всё есть» ничего не означает.
    have = [n for n in _MEASURES if _calls(opener, n)]
    assert len(have) == len(_MEASURES), (
        f"в проходе по экранам видно только {have} из {list(_MEASURES)} — "
        "сломан разбор тела прохода, а не обход"
    )
    missing = [n for n in _MEASURES if not _calls(tabs, n)]
    assert not missing, (
        f"у вкладок снова нет мерок, которые есть у экранов: {missing}"
    )
    assert "coveredWithSelection()" in tabs, "полоса выделения на вкладках не мерится"


def test_the_actions_measure_lives_in_the_single_walk():
    """Мерка действий — в общем обходе, а второго обходчика больше нет.

    Отдельный `check_dead_screens.mjs` брал открывашки по признаку
    `length === 0` и видел 111 экранов из 207; звать его при этом не было ни
    тестом, ни строчкой в CI. Мерка живёт там, где уже есть заглушка,
    затравки и самопроверки, — в одном обходе.
    """
    src = _src()
    assert "const ACTIONS = () =>" in src, "мерки действий в обходе нет"
    assert not (ROOT / "deploy" / "scripts" / "check_dead_screens.mjs").exists(), (
        "вернулся второй обходчик: он видит половину экранов и его никто не зовёт")
    body = _pass_body("for (const { name: fn, args, want, probe } of fns)")
    assert "ACTIONS.toString()" in body, "в проходе по экранам мерку действий не зовут"
    assert "!emptyMode" in body.split("ACTIONS.toString()")[0][-400:], (
        "действия мерятся и в пустом режиме, где экран пуст законно")


def test_the_actions_measure_proves_it_can_see():
    """У мерки действий есть самопроверка, и слепота гасит прогон."""
    src = _src()
    i = src.index("самопроверка мерки действий")
    head = src[max(0, i - 1200):i]
    assert "ACTIONS.toString()" in head, "самопроверка не зовёт саму мерку"
    tail = src[i:i + 500]
    assert "МЕРКА ДЕЙСТВИЙ СЛЕПА" in tail and "exitCode = 2" in tail, (
        "слепая мерка действий не гасит прогон — «мёртвых экранов нет» "
        "ничего не значит")


def test_the_dead_verdict_reads_the_helpers_too():
    """Признак «в коде действий нет» читает и вызванные функции.

    Читая исходник одной открывашки, он объявил мёртвыми восемь экранов, у
    которых действие рисует помощник (`moreBtn` у `openAdminActions`). После
    чтения на уровень вглубь мёртвых оказалось НОЛЬ. Отчёт, зовущий на работу,
    которой нет, — такая же ложь, как пропущенная беда.
    """
    src = _src()
    i = src.index("const canAct =")
    head = src[max(0, i - 900):i]
    assert "typeof window[k] === 'function'" in head, (
        "признак снова читает только саму открывашку и завысит число мёртвых")
    assert "matchAll" in head, "вызванные функции не перебираются"
    assert "МЁРТВЫЕ (ни одного действия, и в коде открывашки их не видно)" in src, (
        "список мёртвых назван так, будто приговор вынесен без чтения кода")
    assert "НЕ НАКОРМЛЕНЫ ЗАГЛУШКОЙ" in src, (
        "«нечего делать» и «данных не досталось» снова в одном списке")


def test_an_erring_screen_is_not_called_nearly_dead():
    """Экран в состоянии ошибки обход НЕ ВИДЕЛ — и в приговоры не идёт.

    Одиннадцать экранов деталей падали на TypeError (`const c = d.contact;` и
    сразу `c.name`, а заглушка вложенного ключа не давала) и показывали
    «Что-то пошло не так». В отчёте они лежали среди «почти мёртвых»: приговор
    по экранам, о которых ничего не известно, плюс охват «207 из 207», в
    котором одиннадцати не видели вовсе.
    """
    src = _src()
    i = src.index("const erred = !!scr.querySelector")
    head = src[i:i + 400]
    assert ".err-msg" in head and ".empty-ico" in head, (
        "признак ошибки читает не разметку: текст сообщения приходит с сервера "
        "и меняется, а `errHtml()`/`empty('⚠️', …)` — нет")
    assert "ОТВЕТИЛИ ОШИБКОЙ" in src, "список экранов с ошибкой не печатается"
    j = src.index("const erred = all.filter(r => r.erred)")
    tail = src[j:j + 500]
    assert "const rows = all.filter" in tail and "!r.erred" in tail, (
        "экраны с ошибкой снова идут в мёртвые, не накормленные и тонкие")


def test_the_error_mark_proves_it_can_see():
    """У признака ошибки своя самопроверка, и слепота гасит прогон.

    Эта проверка была в файле ДВАЖДЫ под одним именем, и работала только
    вторая: Python оставляет последнее определение, первое — мёртвый текст,
    который выглядит как проверка. Поэтому ищем не байтовым окном «столько-то
    знаков до строки отчёта» (окно рвётся от любой вставки рядом — так и
    случилось, когда рядом встала самопроверка слов о сбое), а по границам
    самого блока самопроверки.
    """
    src = _src()
    i = src.index("const es_ = await page.evaluate(")
    j = src.index("самопроверка признака ошибки", i)
    head = src[i:j]
    assert "box.className = 'err-msg'" in head, "самопроверка не кладёт разметку ошибки"
    assert "emp.className = 'empty'" in head, (
        "вторая форма ошибки (пустое состояние со значком) не проверяется")
    # И здесь не окном: гасит ли прогон — это «exitCode сразу за строкой
    # отчёта», а не «в пределах шестисот знаков от неё».
    k = src.index("ПРИЗНАК ОШИБКИ СЛЕП", j)
    assert "exitCode = 2" in src[k:k + 200], (
        "слепой признак не гасит прогон — «экранов с ошибкой нет» ничего не значит")


def test_the_thin_verdict_shows_the_text_it_judges():
    """Тонкий экран назван вместе с НАЧАЛОМ своего текста.

    «1 действие, 54 знака» одинаково выглядит у экрана, которому правда нечего
    показать, у спокойного пустого состояния («Нет диалогов») и у экрана,
    упавшего с ошибкой. По одним числам приговор вынести нельзя, а ради него
    гонять обход заново — минуты.
    """
    src = _src()
    i = src.index("ПОЧТИ МЁРТВЫЕ")
    tail = src[i:i + 400]
    assert "r.sample" in tail, "список тонких экранов снова печатает одни числа"
    j = src.index("sample: sample.replace")
    assert "slice(0, 220)" in src[j:j + 120], "начало текста не ограничено по длине"


def test_a_calm_empty_state_is_not_a_thin_screen():
    """Спокойная пустота — не приговор экрану.

    Из тридцати четырёх «почти мёртвых» восемнадцать оказались здоровыми
    экранами, которым нечего показать: «💬 Нет диалогов», «✉️ Нет кампаний».
    Действий на них мало законно, а список звал разбираться с их вёрсткой.
    Признак читает ту же разметку, что и признак ошибки (`empty()` рисует
    `.empty`), и отличается от него значком.
    """
    src = _src()
    assert "const blank = !erred && !!scr.querySelector('.empty')" in src, (
        "спокойная пустота снова не отличается от тонкого экрана")
    j = src.index("const blank = rows.filter")
    tail = src[j:j + 420]
    # Делит одно правило: `isBlank` = есть пустое состояние И НИ ОДНОЙ строки.
    assert "!isBlank(r)" in tail, "пустые экраны снова идут в «почти мёртвые»"
    assert "ПУСТОЕ СОСТОЯНИЕ (показывать нечего" in src, (
        "список пустых экранов не печатается — они снова среди тонких")
    k = src.index("самопроверка признака ошибки")
    assert "спокойная пустота отличена от ошибки" in src[k:k + 400], (
        "самопроверка не проверяет третью форму — пустоту без значка ошибки")
    # Привязка к окну в байтах уже ломалась от вставки рядом: держим сам
    # вывод признака, а не расстояние до него.
    assert "const caughtBlank = r3.blank && !r3.erred;" in src, (
        "самопроверка не кладёт на экран спокойную пустоту")


def _fat_stub_body() -> str:
    """Тело «толстой» заглушки.

    В обходе ТРИ подмены `window.fetch` (режим отказа, пустой режим, толстый),
    и выбирать первую по тексту нельзя: разбор тогда читает чужую и ничего не
    находит — проверка адресности становится непадающей. Поймано контролем:
    разбор дал один блок `/auth` вместо тринадцати.
    """
    src = _src()
    mark = src.index("for (const k of ARRAY_KEYS) o[k] = ROWS;")
    head = src.rindex("window.fetch = async", 0, mark)
    close = src.index("{", src.index(")", src.index("(", head)))
    depth, j = 0, close
    while j < len(src):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    return src[close:j]


def _stub_route_blocks() -> dict[str, str]:
    """Блоки заглушки по адресам: `if (url.indexOf('…')…)` → тело блока.

    Границы блока считаются по скобкам, а не окном: иначе проверка ниже
    промахнулась бы от любой правки рядом и стала бы непадающей.
    """
    body = _fat_stub_body()
    out: dict[str, str] = {}
    for m in re.finditer(r"if \(url\.indexOf\('([^']+)'\)[^)]*\)\s*", body):
        route, k = m.group(1), m.end()
        if k < len(body) and body[k] == "{":
            depth, j = 0, k
            while j < len(body):
                if body[j] == "{":
                    depth += 1
                elif body[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            blk = body[k:j]
        else:
            blk = body[k:body.index("\n", k)]
        # Один адрес может иметь НЕСКОЛЬКО блоков: заглушка дописывалась
        # волнами. Перезапись оставляла последний, и ключ из первого выглядел
        # как не раздаваемый вовсе — проверка ниже краснела на здоровом коде.
        out[route] = out.get(route, "") + "\n" + blk
    return out


_DETAIL_KEYS = {
    "contact": "/uch/contacts/", "plan": "/global_presence/", "eco": "/ecosystem/",
    "funnel": "/auto_funnel/", "user": "/admin/user/", "campaign": "/narrative/",
    "bot": "/miniapp/bot/", "crm": "/crm_connections/", "endpoint": "/deliveries",
    "memories": "/ai_memory", "duplicates": "/uch/duplicates",
    # Вторая волна: экраны, которые обход видел, но без данных — действия в
    # коде есть, а на экране ни одного.
    "channel": "/channel/", "threads": "/threads", "profile": "/ghost/",
    "mesh": "/content_mesh/", "actions": "/admin/actions", "hops": "/mesh/task/",
    "limit_factors": "/invite/account/", "dressing": "/global_presence/",
    "growth": "/audience", "hot": "/engagement", "circle": "/warmup/",
    "url": "/webhook",
}


def test_the_detail_screens_are_fed_by_route_not_wholesale():
    """Вложенная сущность раздаётся ПО АДРЕСУ, а не всем ответам сразу.

    Одно имя поля на разных адресах значит разное: `plan` на `/subscription` —
    название тарифа СТРОКОЙ (updatePlan(d.plan, …)), и общая запись нарисовала
    бы там «[object Object]» — выдуманную находку, которая в следующий раз
    закрывается списком исключений, и дыра оказывается там, где её не было.
    Та же причина, по которой разведены `proxies` и `accounts`.
    """
    body = _fat_stub_body()
    blocks = _stub_route_blocks()
    assert len(blocks) >= 12, f"адресных блоков в заглушке всего {len(blocks)}"
    scoped = "".join(blocks.values())
    for key, route in _DETAIL_KEYS.items():
        assert route in blocks, f"заглушка не знает адреса {route}"
        # Две законные формы: своим ключом (`o.plan = …`) и верхним уровнем
        # ответа (`Object.assign(o, ent({ hops: … }))`) — у деталей операции и
        # задачи сети сама сущность и есть ответ.
        giv = re.compile(r"o\." + re.escape(key) + r"\s*=|\b" + re.escape(key) + r"\s*:")
        assert giv.search(blocks[route]), (
            f"ключ {key} не раздаётся на {route} — экран детали упадёт "
            f"на TypeError или останется без данных, и обход его не увидит")
        outside = len(giv.findall(body)) - len(giv.findall(scoped))
        assert outside == 0, (
            f"ключ {key} раздаётся ВСЕМ ответам: на другом адресе то же имя "
            f"значит другое, и заглушка нарисует находку, которой нет")
    assert "ARRAY_KEYS" in body, "общий список ключей из заглушки исчез"


def test_the_stub_feeds_only_keys_the_app_actually_reads():
    """Ключ, которого приложение не читает, — выдуманная форма ответа.

    Источник берётся по всему экранному слою (index.html плюс
    `mini_app/screens/*.js`), а не по одному файлу: половина этих экранов
    (`openBot`, `openWebhook`, `openCrm`, `openBotMeshTask`) живёт в вынесенных
    модулях, и поиск по index.html их не видит вовсе — именно поэтому
    `openBot` сначала «не нашлась».
    """
    from tests.miniapp_source import miniapp_source

    ui = miniapp_source()
    for key in _DETAIL_KEYS:
        # Две формы чтения: полем (`d.memories`) и именем в кавычках
        # (`listOf(d, 'memories')`) — вторая у половины списков.
        k = re.escape(key)
        assert re.search(r"\.\s*" + k + r"\b|['\"]" + k + r"['\"]", ui), (
            f"заглушка раздаёт ключ {key}, которого мини-апп не читает: "
            f"это выдуманная форма ответа, и она родит находку, которой нет")


def test_the_route_block_reader_can_actually_fail():
    """Разбор блоков обязан падать: пустой разбор сделал бы тесты выше вечно зелёными."""
    blocks = _stub_route_blocks()
    assert "/transport" in blocks and "o.proxies = 12" in blocks["/transport"]
    assert "o.plan" not in blocks["/transport"], (
        "разбор склеивает соседние блоки — проверка адресности ничего не держит")


def test_the_chrome_button_is_not_the_screens_action():
    """Кнопка общего помощника — не действие экрана.

    `empty()` и `errHtml()` сами рисуют «← Назад» и «↺ Повторить», поэтому при
    чтении вызванных функций на уровень вглубь признак «в коде действия есть»
    срабатывал у любого экрана, который их зовёт, — то есть почти у всех. Три
    экрана-витрины (`s-audience`, `s-invacc`, `s-nodethreads`: числа, график и
    список без единого своего действия) лежали из-за этого в «не накормлены
    заглушкой» — там, куда владелец по жалобе от 28.09 смотреть не станет.

    Призыв к действию, переданный в `empty()` четвёртым аргументом, —
    действие ИМЕННО экрана, и он остаётся признаком.
    """
    src = _src()
    i = src.index("const CHROME = new Set(")
    head = src[i:i + 300]
    for name in ("empty", "errHtml", "toast", "askConfirm"):
        assert f"'{name}'" in head, f"{name} снова считается действием экрана"
    j = src.index("const cta = /empty")
    assert "fn" in src[j:j + 80], (
        "призыв к действию из empty() перестал считаться действием экрана")
    k = src.index("if (seen.has(k) || CHROME.has(k)) continue;")
    assert k > 0, "список общей обвязки собран, но не применён при обходе вызовов"


def test_the_row_count_reaches_the_verdict():
    """Мерку сняли и потеряли по дороге — это хуже, чем не снять.

    Экран со НЕСКОЛЬКИМИ списками (расписание рассылок: запланированные, A/B,
    аналитика) объявлялся «пустым» из-за одного пустого подсписка, то есть не
    мерился вовсе. Я добавил в мерку число строк — и приговор не изменился:
    `acts.set` переносил в отчёт поля по именам, а `rows` в этом списке не
    было, и `!r.rows` было истиной у всех экранов без исключения.
    """
    src = _src()
    i = src.index("const rows = scr.querySelectorAll(")
    assert "'.li, .row, tr" in src[i:i + 140], "строки экрана больше не считаются"
    j = src.index("return { acts, chars, id: scr.id, erred, blank")
    assert "rows" in src[j:j + 140], "мерка строк не возвращается из замера"
    k = src.index("acts.set(shownId, {")
    assert "rows: ac.rows" in src[k:k + 260], (
        "мерка строк не доезжает до отчёта — приговор снова слеп")
    m = src.index("const isBlank = (r) =>")
    assert "!r.rows" in src[m:m + 80], "ведро «пусто» снова не смотрит на строки"


def test_one_rule_divides_empty_from_thin():
    """Экран, не попавший ни в одно ведро, исчезает из отчёта совсем."""
    src = _src()
    i = src.index("const isBlank = (r) =>")
    tail = src[i:i + 400]
    assert "const blank = rows.filter(r => isBlank(r)" in tail
    assert "!isBlank(r)" in tail, "«тонко» и «пусто» снова делят разные правила"


def test_the_empty_bucket_shows_the_text_it_judges():
    """«Пусто» без образца — такой же приговор без дела, как «1 действие»."""
    src = _src()
    i = src.index("blank.map(r =>")
    assert "r.sample" in src[i:i + 120], "ведро «пусто» снова печатает одни имена"


def test_a_flag_parameter_is_never_fed_a_value():
    """Единица в параметр-флаг — просьба к экрану НЕ открываться.

    Пять открывашек (`openGlobalPresence`, `openGpDetail`, `openAdminActions`,
    `openAdminPayments`, `openAdminReports`) носят последним параметром `more`
    — «догрузить страницу, экран не открывать». Обход звал
    `openGpDetail(1,1,1)`, экран честно не открывался, а в отчёте значился «не
    накормлен заглушкой»: диагноз был не тот.
    """
    src = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    src += "\n".join(p.read_text(encoding="utf-8")
                     for p in sorted((ROOT / "mini_app" / "screens").glob("*.js")))
    for fn in ("openGlobalPresence", "openGpDetail", "openAdminActions",
               "openAdminPayments", "openAdminReports", "openBotSubs"):
        m = re.search(r"function " + fn + r"\(([^)]*)\)", src)
        assert m, f"{fn} пропала — проверку надо переписать, а не удалять"
        last = [p.strip() for p in m.group(1).split(",") if p.strip()][-1]
        assert "=" in last, (
            f"у {fn} последний параметр «{last}» без значения по умолчанию: "
            "обход подставит в него единицу")
    out = subprocess.run([sys.executable, str(_OPENERS)], capture_output=True,
                         text=True, check=True).stdout
    line = next(l for l in out.splitlines() if l.startswith("openGpDetail"))
    assert line.split()[0] == "openGpDetail|1|1", (
        f"обход снова зовёт открывашку с флагом: {line}")


def test_the_stub_answers_an_array_where_the_route_does():
    """Пять ручек отдают голый список, а не объект.

    Заглушка, всегда отвечавшая объектом, оставляла эти экраны пустыми — и
    пустота была её собственной: в отчёте они лежали в «показывать нечего».
    """
    src = _src()
    i = src.index("const ARR = [")
    block = src[i:src.index("return ok(o);", i)]
    for route in ("/miniapp/swarm", "/miniapp/ecosystems", "/miniapp/physics",
                  "/miniapp/graph/overlaps", "/miniapp/content_meshes"):
        assert f"'{route}'" in block, f"{route} снова отвечает объектом"
    assert "return ok(ROWS.slice(0, 12).map(make))" in block, (
        "массивный маршрут собран, но ответ остался объектом")


def test_the_fed_keys_are_the_ones_the_screens_read():
    """Придуманный ключ даёт не «меньше данных», а ДРУГОЙ экран.

    `virtual_admin: true` вместо объекта настроек, `{done,total}` вместо
    `applicable`, `hop/bot_name` вместо `step/from_name/to_name`, статус
    `'scheduled'`, которого нет в `database/db.py: update_broadcast`, — каждый
    такой ключ прятал действия экрана и уводил приговор.
    """
    src = _src()
    blocks = _stub_route_blocks()
    gp = blocks.get("/global_presence/", "")
    assert "virtual_admin: { enabled: true" in gp, "настройки администратора снова флагом"
    assert "applicable:" in gp, "блок пакетных операций снова не включается"
    assert "eligible:" in gp and "installed:" in gp
    mesh = blocks.get("/mesh/task/", "")
    assert "from_name" in mesh and "to_name" in mesh and "step:" in mesh, (
        "шаг трассы снова кормится чужими именами")
    i = src.index("if (url.indexOf('/miniapp/broadcasts')")
    bc = src[i:i + 900]
    assert "status: ['pending', 'sending', 'done', 'failed']" in bc, (
        "статуса 'scheduled' у рассылок не бывает (database/db.py: "
        "update_broadcast) — экран снова останется пустым")


def test_a_nested_field_is_fed_as_the_screen_reads_it():
    """`t.fields.map` без проверки — экран падал, а находка была выдумкой.

    Шаблон виджета сервер отдаёт со списком полей всегда
    (`services/bot_widgets.py: templates_public`), поэтому экран читает
    `t.fields.map` сразу. Плоская запись заглушки этого ключа не знала, и
    обход сообщал о падении, которого в приложении нет.
    """
    tpl = _stub_route_blocks().get("/widgets/templates", "")
    assert "fields: [" in tpl, "шаблон виджета снова без списка полей"
    assert "kind: 'text'" in tpl and "need: true" in tpl, (
        "поле без kind/need рисуется не тем вводом, что в приложении")
    assert "packed:" in tpl and "votes:" in tpl, (
        "экран печатает размер и наличие голосов — без них снова «undefined»")


def test_the_error_marker_checks_itself_on_a_clean_screen():
    """В режиме сбоя живой экран САМ в состоянии ошибки.

    Самопроверка признака проверялась на нём — и третий корень («спокойная
    пустота отличена от ошибки») проваливался всегда: `erred` находит
    `.err-msg` в любом месте экрана, и чужая разметка перебивала подложенную.
    Отчёт писал «ПРИЗНАК ОШИБКИ СЛЕП», то есть объявлял негодной мерку, а
    негодной была площадка — ровно в том режиме, ради которого признак нужен.
    """
    src = _src()
    i = src.index("const es_ = await page.evaluate(")
    block = src[i:i + 1400]
    assert "real.classList.remove('show')" in block, (
        "самопроверка признака ошибки снова судит живой экран")
    assert "scr.className = 'screen show'" in block, "своей площадки нет"
    assert "real.classList.add('show')" in block, (
        "площадку не вернули — дальше обход мерил бы не тот экран")
    assert "dirty" in block, (
        "грязная площадка должна называться своим именем, а не «мерка слепа»")


def test_the_hidden_failure_verdict_is_judged_before_the_sweep_clicks():
    """Проход сам включает режим выбора и жмёт «Все» — список перерисовывается.

    `chSelAll()` затирал блок ошибки, и `openChannels` попадал в находки,
    хотя ошибку показывает правильно. Мерка, судящая экран после собственных
    нажатий, судит свою работу.
    """
    src = _src()
    verdict = src.index("СБОЙ СКРЫТ")
    clicks = src.index("const sel = await coveredWithSelection();")
    assert verdict < clicks, (
        "приговор о скрытом сбое снова считается после нажатий прохода")


def test_the_hidden_failure_verdict_waits_for_the_screen_to_speak():
    """Опрос — до приговора, и он прерывается, как только экран сказал.

    Привязка — по границам блока, а не по окну в байтах: окно `src[i:i+1600]`
    уже дважды ломалось от вставки рядом, и проверка падала там, где мерка была
    цела.
    """
    src = _src()
    start = src.index("if (failMode && opened) {")
    verdict = src.index("СБОЙ СКРЫТ", start)
    block = src[start:verdict]
    assert "for (let i = 0; i < 12; i++)" in block, (
        "мерка снова судит экран со спиннером: отказ fetch доходит до catch "
        "через микрозадачи")
    poll = block.index("for (let i = 0; i < 12; i++)")
    assert "break;" in block[poll:], "ждём до конца даже когда экран уже сказал"


def test_a_screen_that_asked_nothing_is_not_accused():
    """Приговор требует хотя бы одной пятисотки — форма, не ходившая к серверу,
    молчит законно.

    Условие приговора ищем регуляркой: к нему уже добавилось `loadsOnOpen`, и
    поиск точной строки падал на верной мерке.
    """
    src = _src()
    assert "window.__failServed" in src, (
        "без счётчика пятисоток приговор требовал бы разметки ошибки от формы, "
        "которая к серверу не обращалась вовсе")
    verdict = re.search(r"if \([^)]*mine\.length && !said\) \{\s*\n\s*hidFail\.push", src)
    assert verdict, (
        "приговор больше не смотрит на счётчик пятисоток: экран, ничего не "
        "спросивший, снова можно обвинить в сокрытии")


def test_the_words_about_a_failure_count_as_a_signal():
    """Экран может сказать о сбое своей разметкой — это не беда, а другая форма."""
    src = _src()
    assert "FAIL_PHRASE" in src and "indexOf(FAIL_PHRASE)" in src, (
        "мерка, знающая одну форму записи, объявит бедой чужую: первой "
        "находкой стал openBotNote со своим #noteErr и своей «↺ Повторить»")
    assert "самопроверка слов о сбое" in src, (
        "признак по фразе без самопроверки — «сбой нигде не скрыт» ничего "
        "не означает")
    assert "const failMode = !!process.env.MINIAPP_FAIL;" in src, (
        "в fail-en фраза приходит по-английски, errRu подставляет текст "
        "самого экрана — признак по фразе там не работает")

def test_the_sweep_cannot_be_torn_by_a_page_reload():
    """Срыв прохода — не находка приложения, а потерянный замер.

    Приложение, не найдя SDK, тянет его с telegram.org и на `onload` делает
    `location.reload()`. Одной метки в sessionStorage не хватило: ветка
    «ретрай уже был» её СНИМАЕТ, и после первой загрузки защиты нет — проход
    рвался на случайном экране (`openShieldCheck`), причём через раз.
    """
    src = _src()
    assert "route('**://telegram.org/**'" in src, (
        "запрос к CDN снова не отменяется — перезагрузка страницы вернётся")
    assert "route.abort()" in src
    assert "__sdk_cdn_try" in src, "вторая защита (метка попытки) тоже нужна"
    assert "ОБХОД СОРВАЛСЯ НА ВЫЗОВАХ" in src, (
        "молча потерянный экран хуже упавшего прохода: отчёт выглядит полным")


def test_only_a_screen_that_loads_on_open_is_accused_of_hiding_a_failure():
    """Счётчик пятисоток общий на страницу — одного его мало.

    Поздний ответ предыдущего экрана или фоновый опрос увеличивают счётчик, а
    виноватым выходит текущий экран: так в находки попали `openUchAI`
    (ассистент ждёт вопроса) и `openGlobalSearch` (поиск ждёт нажатия).
    """
    src = _src()
    assert ("const code = await page.evaluate" in src
            and "const loadsOnOpen = code.loads;" in src), (
        "приговор снова судит экран, который при открытии ничего не грузит")
    assert "if (loadsOnOpen && mine.length && !said)" in src
    assert "/\\bapi\\s*\\(/.test(all)" in src, (
        "признак загрузки ищется не по форме вызова — а именно на имени "
        "мерки уже трижды врали за день")


def test_a_hung_opener_is_a_finding_not_a_torn_sweep():
    """Открывашка, которая не возвращается, рушила весь прогон.

    Живой случай 06.11.2026: `openShieldCheck` — двести шестой экран из двухсот
    восьми — не возвращался, обещание внутри страницы оставалось неразрешённым,
    и Playwright сообщал «Resulting promise was garbage collected». Отчёт был
    без охвата, а выглядело это как перезагрузка страницы, хотя навигации не
    было вовсе: искали в CDN Телеграма и в `location.reload()`, а дело было в
    висящем `await api(...)`. Такой экран — находка сама по себе: пользователь
    остался бы на спиннере навсегда.
    """
    src = _src()
    assert "const OPENER_MS" in src, (
        "потолка ожидания открывашки нет — один висящий экран снова унесёт "
        "весь прогон")
    i = src.index("r = await page.evaluate(async ({ name, a, ms })")
    block = src[i:i + 900]
    assert "Promise.race" in block and "{ hung: ms }" in block, (
        "ждём без потолка: обещание страницы может быть собрано сборщиком, и "
        "это не отличимо от находки")
    assert "ms: OPENER_MS" in block, "потолок должен приходить из константы"
    assert "if (r.hung)" in src and "НЕ ВЕРНУЛАСЬ за" in src, (
        "висящая открывашка должна попасть в находки, а не просто не помешать")


def test_a_torn_call_says_whether_the_page_went_anywhere():
    """Срыв вызова я дважды объяснил перезагрузкой — и дважды лечил не то.

    Ни метка в sessionStorage, ни отмена запросов к telegram.org срыв не убрали,
    потому что доказательства навигации не было ни разу: «страница
    перезагрузилась» было догадкой, записанной в отчёт как факт. Свидетель
    навигаций делает догадку проверяемой: при сорванном вызове отчёт говорит,
    уходила страница с адреса или нет.
    """
    src = _src()
    assert "page.on('framenavigated'" in src, (
        "без свидетеля навигаций причина срыва снова будет догадкой")
    assert "navWatch = true;" in src, (
        "первая загрузка — не навигация обхода; без этого свидетель считает её")
    assert "СТРАНИЦА НИКУДА НЕ УХОДИЛА" in src, (
        "пустой список навигаций — это вывод, а не отсутствие вывода")
    i = src.index("if (torn.length) {")
    assert "navs.length" in src[i:i + 400], (
        "свидетель должен говорить именно при сорванном вызове")


def _measure(src: str, head: str, tail: str) -> str:
    """Тело одной мерки: от её заголовка до конца её обхода элементов."""
    i = src.index(head)
    return src[i:src.index(tail, i)]


def test_a_collapsed_fold_is_not_measured_as_if_it_were_drawn():
    """Самая частая находка обхода 13.12.2026 оказалась ложью инструмента.

    «ЗАКРЫТО 8: div.mini-bar-lbl под div.tab «Пн»» приходило с восьми экранов.
    Проверено прямо, щупом в браузере: названия дней недели лежат в свёрнутой
    `<details class="home-fold">`, Chrome прячет её нутро через
    `::details-content { content-visibility: hidden }` — коробки и
    прямоугольники остаются (верх 816–830 при полосе вкладок 787–844), поэтому
    `elementFromPoint` честно возвращает вкладку, а нарисовано там НИЧЕГО.
    Три строковых свойства (`display`, `visibility`, `opacity`) этого не видят:
    ни одно из них не меняется. Видит ровно `checkVisibility()`, и у того же
    элемента он возвращает false.

    Поэтому каждая мерка, которая судит по ГЕОМЕТРИИ, обязана спрашивать
    `checkVisibility()`. Строковые свойства остаются рядом: метод не проверяет
    `visibility` и `opacity`, если его об этом не просить.
    """
    src = _src()
    for head, tail in (
        ("const CLIPPED = () => {", "\nconst COVERED"),
        ("const COVERED = () => {", "\nconst SCROLL_END"),
        ("const ACTIONS = () => {", "\nconst MUTE"),
        ("const low = await page.evaluate(() => {", "return out.slice(0, 6);"),
    ):
        body = _measure(src, head, tail)
        assert "checkVisibility" in body, (
            f"мерка «{head}» судит по геометрии, но не спрашивает "
            "checkVisibility(): нутро свёрнутой <details> она снова посчитает "
            "нарисованным")

    assert len(re.findall(r"checkVisibility && !", src)) >= 4, (
        "запас на отсутствие метода обязателен: без него старый Chromium "
        "уронит весь обход вместо одной находки")


def test_a_variant_parameter_is_never_fed_an_id():
    """Единица в параметре-варианте — не «какой-нибудь id», а чужой вызов.

    Живой случай 13.12.2026: список открывашек звал `openAdminUserAssets(1)`,
    экран ставил `ADM_UA_KIND = 1`, читал `d[1]`, получал `undefined.length` и
    попадал в отчёт как «ОТВЕТИЛ ОШИБКОЙ». Тот же экран в одиночном прогоне,
    без аргумента, открылся без единой находки — то есть беда была в мерке.

    Держим ОБА направления: вариант и булев флаг не получают значения, а
    настоящий id в той же подписи — получает. Иначе «починка» сводится к тому,
    что обход перестаёт подставлять аргументы вовсе и экраны деталей снова
    становятся непокрытыми.
    """
    out = subprocess.run([sys.executable, str(_OPENERS)], capture_output=True,
                         text=True, check=True, timeout=120).stdout
    calls = {l.split()[0].split("|")[0]: l.split()[0] for l in out.splitlines() if l.strip()}
    bare = {
        "openAdminUserAssets": "kind",      # что показать, а не какую запись
        "openResourceFarm": "tab",
        "opsGo": "status",
        "openProxyPool": "filter",
        "openUniCampaign": "kind",
        "showDiscoveredBots": "more",       # булев «догрузить ещё»
    }
    for fn, why in bare.items():
        assert calls.get(fn) == fn, (
            f"обход зовёт {calls.get(fn)}: единица уходит в «{why}» — это "
            "другой вызов, а не другой id")
    kept = {"openWarmupLog": "openWarmupLog|1", "nrOpenAssets": "nrOpenAssets|1",
            "spcOpenEditor": "spcOpenEditor|1", "openSemPerson": "openSemPerson|1",
            "openEcoDetail": "openEcoDetail|1|1", "openGpDetail": "openGpDetail|1|1"}
    for fn, want in kept.items():
        assert calls.get(fn) == want, (
            f"{fn}: id перестал подставляться ({calls.get(fn)}) — экран детали "
            "снова станет непокрытым")


def test_a_five_hundred_is_blamed_on_whoever_asked_for_it():
    """Находка «СБОЙ СКРЫТ» переезжала с экрана на экран без правок в коде.

    Счётчик отданных пятисоток был общий, на всю страницу, и запрос, начатый
    ПРОШЛОЙ открывашкой, доезжал уже на следующем экране — его пятисотка
    приписывалась ему. Отсюда находка, которая в каждом прогоне называла другой
    экран: openComplaints, openBotWebhook, igNewWebhook, nrOpenAssets. Паузы
    перед обнулением не хватает в принципе: запрос живёт дольше любой разумной
    паузы.

    Метка ставится в момент ВЫЗОВА fetch — тем кодом, который и будет разбирать
    ответ. И к мерке обязан идти знаменатель: без него «сбой никто не скрыл» не
    отличить от «пятисотку не получил никто», а после перехода на метку
    ошибиться здесь стало легче всего — достаточно не поставить метку.
    """
    src = _src()
    assert "window.__failByFn" in src and "window.__sweepFn" in src, (
        "пятисотки снова считаются одним счётчиком на всю страницу — находка "
        "«СБОЙ СКРЫТ» опять будет называть случайный экран")
    assert "(window.__failByFn || {})[window.__sweepFn] || 0" in src, (
        "находка снова читает общий счётчик страницы вместо своего")
    i = src.index("window.__failByFn[who]")
    assert "window.__sweepFn" in src[i - 400:i], (
        "метку перестали брать в момент вызова fetch")
    assert "МЕРКА СКРЫТОГО СБОЯ СЛЕПА" in src, (
        "у мерки скрытого сбоя снова нет знаменателя: «никто не скрыл» не "
        "отличить от «пятисотку никому не отдали»")
    # Знаменатель обязан печататься РОВНО там, где мерка работает. Сама мерка
    # стоит под `if (failMode && opened)`: в режиме английской ошибки её нет
    # намеренно (тело ошибки по-английски, слова `saidFail` русские, и экран,
    # честно показавший английскую фразу, числился бы скрывшим сбой — этот
    # случай ловит мерка английского). Попытка включить метку «и там тоже»
    # напечатала знаменатель с нулём и уронила прогон кодом 2 на пустом месте.
    assert "if (failMode && opened) {" in src, (
        "мерка скрытого сбоя больше не привязана к режиму отказа — проверка "
        "знаменателя ниже перестала что-либо значить")
    assert "if (failMode || failEnMode) {" not in src, (
        "метка или знаменатель снова включены в режиме английской ошибки, где "
        "мерки скрытого сбоя нет: прогон упадёт на нуле, которого не замеряли")


def test_only_the_screens_own_request_counts_as_its_hidden_failure():
    """Чужая пятисотка, начатая чужим таймером, — не дефект этого экрана.

    Метка по открывашке убрала переезд находки с экрана на экран, но не весь
    источник: запрос, запущенный ТАЙМЕРОМ прошлого экрана, действительно
    начинается в окно следующей открывашки, и меткой такое не отсекается по
    построению. Так в находку попали каталог ниши с адресом
    `/api/miniapp/url_ticket` — ручкой, которой в его коде нет вовсе, — и форма
    чистки контактов, у которой при открытии запроса нет ни одного.

    Имя ручки — единственный признак, по которому своё отличается от чужого, и
    он берётся ИЗ КОДА экрана, а не из списка исключений: список закрыл бы
    заодно и настоящую дыру, причём молча.
    """
    src = _src()
    assert "window.__failUrls" in src, (
        "адреса отданных пятисоток снова не сохраняются — находку «СБОЙ СКРЫТ» "
        "нечем доказать")
    assert "const paths = new Set();" in src and "\\/api\\/miniapp\\/([\\w-]+)" in src, (
        "список ручек, которые называет код экрана, больше не собирается: "
        "своя пятисотка перестала отличаться от чужой")
    assert "if (loadsOnOpen && mine.length && !said) {" in src, (
        "находка снова считает ЛЮБУЮ пятисотку страницы своей")
    assert "if (mine.length) gotFail++;" in src, (
        "знаменатель снова считает чужие пятисотки — «никто не скрыл» будет "
        "делиться на завышенное число и выглядеть надёжнее, чем есть")


def test_a_modal_whose_body_js_writes_is_filled_before_it_is_measured():
    """Окно, чьё тело вставляет JS, в разметке ПУСТО.

    Комментарий над обходом окон утверждал, что содержимое окон статично, и
    поэтому все мерки осматривали у таких окон пустую коробку. Находок там не
    будет никогда — и это неотличимо от «проверено и чисто». Пустыми мерились
    пять окон из восьмидесяти двух; едва их дозаполнили, первая же находка
    нашлась сразу: карточка диалога писала на экран «id undefined».

    Заполняющая функция ищется ПО КОДУ (та, что зовёт `showModal('<id>')` или
    сама вешает окну `show`), а не берётся из списка пар «окно — функция»:
    список устаревает молча и ровно в ту сторону, где перестают мерить.
    """
    src = _src()
    assert "const filler = await page.evaluate" in src, (
        "окна с телом от JS снова мерятся пустыми")
    assert "\"showModal('\" + i + \"')\"" in src, (
        "заполняющая функция снова берётся не из кода")
    assert "окон, осмотренных ПУСТЫМИ" in src, (
        "знаменатель пропал: «в окнах находок нет» снова ничего не значит")
    assert "for (const arg of [1, '00000000-0000-4000-8000-000000000001'])" in src, (
        "пробный вызов снова один: окно, открываемое по uuid контакта, "
        "с единицей молча возвращается и остаётся пустым")
    assert "body.len < 40 && !body.ctrl" in src, (
        "форма с полем ввода и парой слов подписи попадёт в непроверенные — "
        "ложный знаменатель хуже отсутствующего")


def test_a_product_name_is_not_an_english_sentence():
    """«Telegram For You» и «TON Connect» — названия, а не английская фраза.

    В режиме английской ошибки мерка объявляла находками две строки целиком
    по-русски: «Это внутренний отбор Infragram, а не Telegram For You» (в «For
    You» два служебных слова разом) и «Подключите свой кошелёк через TON
    Connect» (слово-признак плюс три латинских слова). Две ложные находки на
    двести пятьдесят пять экранов — ровно та цена, за которую мерку в
    следующий раз выключат совсем.

    Названия вырезаются ДО разбора. Из настоящей английской фразы они не
    выпадут: там признаки есть и помимо них — это проверяется вторым
    направлением.
    """
    src = _src()
    i = src.index("const ENGLISH = ")
    body = src[i:src.index("\nconst GIBBERISH", i)]
    assert "const NAMES = " in body and ".replace(NAMES, ' ')" in body, (
        "названия продуктов снова разбираются как английская речь")
    for name in ("Telegram For You", "TON Connect", "Infragram"):
        assert name in body, f"название «{name}» выпало из списка — находка вернётся"
    # Второе направление: самопроверочная фраза обязана остаться находкой даже
    # после вырезания названий, иначе «починка» просто ослепила мерку.
    assert "the account is not allowed to do that" in src, (
        "самопроверочная английская фраза пропала — доказательства, что мерка "
        "ещё видит, больше нет")
    assert "hits.push('[' + [...marks].join(',') + '] '" in body, (
        "подсказка снова не называет слова, по которым сработала: проверить её "
        "нельзя — кусок режется по девяноста знакам")


def test_english_is_measured_in_every_mode_and_proven_in_every_mode():
    """Мерку английского завели ради ответа сервера и там же заперли.

    Английский приходит и в ОБЫЧНОМ режиме, из данных: на экране доставки стояла
    дословная причина Telegram «Connection timed out» — единственная строка,
    ради которой на этот экран и заходят, и нечитаемая для владельца, который
    по-английски не читает. Мерка эту строку видела и молчала, потому что
    работала только в режиме английской ошибки.

    Теперь она работает всегда: находкой в режиме английской ошибки (разметка
    там по-русски, значит английское пришло из ответа) и подсказкой в
    остальных, где законная латиница тоже есть. А раз работает всегда — и
    доказывать, что она видит, обязана всегда: самопроверка под `if
    (failEnMode)` означала бы, что в трёх режимах из четырёх «английского нет»
    не значит ничего.
    """
    src = _src()
    # Строка, которая ОТКРЫВАЕТ блок с самопроверкой: в ней не должно быть
    # условия на режим.
    i = src.index("const es = await page.evaluate")
    brace = src.rfind("{", 0, i)
    opener = src[src.rfind("\n", 0, brace) + 1:brace + 1]
    assert "failEnMode" not in opener, (
        "самопроверка мерки английского снова заперта режимом "
        f"(«{opener.strip()}»), а сама мерка работает во всех: «английского "
        "нет» в трёх режимах из четырёх опять ничего не значит")

    # Мерка обязана отчитываться в каждом режиме, а не только в своём.
    assert src.count("(failEnMode ? problems : hints)") == 2, (
        "английский на экране и на вкладке снова уходит в отчёт только в "
        "режиме английской ошибки")
    assert "(failEnMode ? report : hints)" in src, (
        "английский в окне снова уходит в отчёт только в одном режиме")


def test_a_function_inside_another_is_not_called_as_if_it_were_global():
    """`push` из вложенной функции — не открывашка, а замыкание фабрики.

    Живой случай 14.12.2026: разбор искал `push('s-…')` в теле функции
    насквозь, вместе с вложенными. Из-за этого в списке стояли фабрики
    `createMimvoxCore` и `createTonWalletCore` — их вызов не показывает ничего,
    экран показывает замыкание внутри — и само замыкание `open`, которого
    снаружи по имени нет вовсе. Обход звал все три, оставался на `s-home` и
    писал «открывашка не открыла свой экран»: находка о списке, а не о приложении.

    Второе направление важнее первого: выкинуть вложенные мало, иначе два
    экрана остаются без единой открывашки. Снаружи к ним ведёт однострочная
    обёртка (`openMimvox`, `openTonWallet`), и она выводится из исходника.
    """
    out = subprocess.run([sys.executable, str(_OPENERS)], capture_output=True,
                         text=True, check=True, timeout=120).stdout
    lines = [l for l in out.splitlines() if l.strip()]
    names = {l.split()[0].split("|")[0] for l in lines}
    for fabric in ("createMimvoxCore", "createTonWalletCore"):
        assert fabric not in names, (
            f"{fabric} — фабрика: её вызов создаёт замыкание и не открывает "
            "ничего, обход снова будет мерить домашний экран под её именем")
    assert "open" not in names, (
        "`open` объявлена внутри фабрики кошелька: снаружи такого имени нет")
    for wrapper, screen in (("openMimvox", "s-mimvox"), ("openTonWallet", "s-tonwallet")):
        got = [l for l in lines if l.split()[0].split("|")[0] == wrapper]
        assert got and got[0].endswith(" " + screen), (
            f"{wrapper} пропала из списка ({got}): экран {screen} снова "
            "никем не открывается и выпадает из охвата целиком")


def test_the_sweep_scrolls_to_the_end_twice():
    """Упор прокрутки меняет страницу — значит одного прохода мало.

    На конце списка показывается кнопка «наверх», и обработчик прокрутки
    добавляет экрану запас под неё. Обработчик вызывается не в том же такте,
    что присвоение `scrollTop`: первый проход возвращал «доехали», а к моменту
    мерки ящик был уже не в упоре — ровно на высоту нового запаса. Отсюда
    пришли три находки «закрыто под кнопкой наверх» УЖЕ ПОСЛЕ того, как запас
    в приложении завели: мерка мерила промежуточное состояние.
    """
    src = _src()
    assert "async function scrollToEnd()" in src, (
        "прокрутка в упор снова одним проходом — находки будут про "
        "промежуточное состояние страницы")
    i = src.index("async function scrollToEnd()")
    body = src[i:src.index("\n}", i)]
    assert body.count("SCROLL_END.toString()") == 2 and "waitForTimeout" in body, (
        "в упор надо въехать дважды с паузой: между проходами страница "
        "успевает дорисовать то, что появляется на конце")
    assert src.count("SCROLL_END.toString()") == 2, (
        "кто-то снова зовёт SCROLL_END напрямую в обход помощника")


def test_the_app_is_opened_over_http_so_its_modules_load():
    """Восемнадцать модулей грузятся по абсолютному пути — под file:// их нет.

    `import('/miniapp/planner_agenda.js')` под `file://` уходит в корень
    файловой системы, импорт отказывает, и экран показывает общую ошибку.
    Обход сообщал «ОТВЕТИЛИ ОШИБКОЙ» про планировщик, облако, строителя сетей
    и ленту уведомлений — четыре экрана, которые в проде работают. Проверено
    прямо: те же семь экранов на loopback-origin дали ноль ошибок.
    """
    src = _src()
    assert "autoServer" in src and "listen(0, '127.0.0.1'" in src, (
        "обход снова открывает приложение файлом — модули по абсолютному пути "
        "не загрузятся, и экраны уйдут в ошибку не по своей вине")
    i = src.index("autoServer = http.createServer")
    block = src[i:i + 1200]
    assert "'/miniapp/'" in block, (
        "статика обязана отдаваться и по `/miniapp/`: именно оттуда страница "
        "просит свои модули")
    assert "res.writeHead(403)" in block, (
        "путь приходит из страницы — наружу из mini_app отдавать нельзя")


def test_the_words_about_a_failure_are_not_one_phrase():
    """Приговор «сбой скрыт» требовал не честности, а определённой формулировки.

    Два экрана говорили о сбое своими словами — вебхук «Не удалось узнать
    статус», жалобы «Категории недоступны. Вернитесь и откройте раздел заново»
    — и оба попадали в находки, хотя ничего не скрывали. Но расширенный список
    опасен обратным: если в него попадёт слово из СПОКОЙНОЙ пустоты, приговор
    отменится молча и навсегда. Поэтому обход на каждом прогоне проверяет обе
    стороны и без этой проверки объявляет себя слепым.
    """
    src = _src()
    assert "const FAIL_WORDS" in src and "const saidFail" in src, (
        "слово о сбое снова ищется одной фразой — экраны, сказавшие правду "
        "своими словами, опять станут находками")
    assert src.count("saidFail(fs.text)") == 2, (
        "приговор и выход из ожидания должны судить об одном и том же")
    i = src.index("const ownWords")
    block = src[i:i + 900]
    assert "every(saidFail)" in block and "every((t) => !saidFail(t))" in block, (
        "список слов проверяется только на ловлю: без проверки на спокойную "
        "пустоту он однажды отменит приговор вовсе")
    assert "!ownWords || !calmQuiet" in src, (
        "самопроверка без влияния на итог — это печатная строка, а не проверка")
