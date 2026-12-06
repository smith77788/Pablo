"""Текст ошибки, который доходит до владельца, написан по-русски.

Владелец не читает по-английски. Фронтовый `errRu` считает сообщение русским,
если в нём есть хоть одна кириллическая буква, — поэтому восемь мест в API,
которые строили текст как f"Ошибка: {str(exc)}", проводили английское тело
исключения (Telethon, asyncpg, aiohttp) прямо на экран под русским префиксом.
Закрыто в единственной двери наружу — `_err`.

Проверка должна печатать знаменатель и доказывать, что видит, с обеих сторон:
русские тексты (их больше тысячи) она не трогает, а реальные сообщения
библиотек ловит. Иначе «английского нет» означает лишь «мерка молчит».
"""

from __future__ import annotations

import glob
import re

from services.mini_app_api import _err, _looks_english, _owner_ru

_RU = re.compile(r"[А-Яа-яЁё]")
# Литерал в коде может содержать f-подстановку. На экран попадает её ЗНАЧЕНИЕ
# (имя канала, список полей), а не выражение `', '.join(sorted(allowed))`, —
# поэтому выражение здесь заменяется нейтральным словом: проверяем слова
# автора, а не внутренности f-строки.
_SUBST = re.compile(r"\{[^{}]*\}")


def _err_literals():
    """Все русские литералы, которые уходят в `_err`, с местом в коде."""
    out = []
    for path in sorted(glob.glob("services/mini_app_*.py")):
        src = open(path, encoding="utf-8").read()
        for m in re.finditer(
            r"(?<![A-Za-z0-9_])_err\(\s*(?:f?\"([^\"\\]{0,300})\"|f?'([^'\\]{0,300})')",
            src,
        ):
            text = m.group(1) or m.group(2) or ""
            if not _RU.search(text):
                continue
            out.append((f"{path}:{src[: m.start()].count(chr(10)) + 1}", text))
    return out


# Настоящие сообщения, которые владелец видел бы на экране: Telethon, asyncpg,
# aiohttp, стандартная библиотека, баг рендера в самом мини-аппе.
_REAL_ENGLISH = [
    "Chat admin privileges are required to do that",
    "The user has blocked peer invitations",
    "A wait of 300 seconds is required (caused by ResolveUsernameRequest)",
    "cannot perform operation: another operation is in progress",
    "connection was closed in the middle of operation",
    "Cannot connect to host 1.2.3.4:1080 ssl:default",
    "Peer id invalid",
    "Cannot read properties of undefined (reading 'id')",
    "No such file or directory",
    "server rejected the request",
]


def test_russian_error_texts_are_not_touched():
    lits = _err_literals()
    changed = [
        f"{where}: {text!r} -> {_owner_ru(_SUBST.sub('значение', text))!r}"
        for where, text in lits
        if _owner_ru(_SUBST.sub("значение", text)) != _SUBST.sub("значение", text)
    ]
    assert len(lits) > 1000, (
        f"русских текстов ошибок на проверке всего {len(lits)} — сломан разбор, "
        "а не код: мерка перестала их находить"
    )
    assert not changed, (
        f"русский текст ошибки испорчен очисткой (проверено {len(lits)}): "
        f"{changed[:5]}"
    )


# Русские тексты с латиницей внутри: имя поля, название канала, адрес прокси,
# значение статуса. Одно служебное слово тут не фраза — иначе владелец
# перестал бы узнавать, О ЧЁМ ошибка.
_RUSSIAN_WITH_LATIN = [
    "Некорректное значение: from",
    'Канал "The Daily" не найден',
    "Прокси socks5://host.example:1080 не отвечает",
    "Недопустимое поле. Доступны: alias, title",
    "Операцию нельзя запустить сейчас в статусе «paused»",
    "Бот @my_shop_bot уже добавлен",
]


def test_latin_inside_a_russian_message_is_not_a_phrase():
    spoiled = [s for s in _RUSSIAN_WITH_LATIN if _owner_ru(s) != s]
    assert not spoiled, (
        f"русский текст испорчен из-за латинского слова внутри "
        f"(образцов {len(_RUSSIAN_WITH_LATIN)}): {spoiled}"
    )


def test_a_real_english_exception_never_reaches_the_owner():
    leaked = [s for s in _REAL_ENGLISH if _looks_english(_owner_ru(s))]
    assert not leaked, (
        f"английский текст дошёл до владельца (образцов {len(_REAL_ENGLISH)}): "
        f"{leaked}"
    )
    mute = [s for s in _REAL_ENGLISH if not _RU.search(_owner_ru(s))]
    assert not mute, f"после очистки текст без кириллицы: {mute}"


def test_the_russian_head_of_the_message_is_kept():
    """Владельцу важно ЧТО не получилось; это знает место вызова, не библиотека."""
    got = _owner_ru("Не удалось добавить прокси: Cannot connect to host 1.2.3.4")
    assert got.startswith("Не удалось добавить прокси"), got
    assert "Cannot" not in got, got
    bare = _owner_ru("cannot perform operation: another operation is in progress")
    assert _RU.search(bare), bare
    assert "operation" not in bare, bare


def test_the_cleaning_is_wired_into_the_single_door():
    """`_owner_ru` в самом `_err`, до сборки тела, а не только объявлена рядом."""
    src = open("services/mini_app_api.py", encoding="utf-8").read()
    lines = src.splitlines()
    start = next(
        i for i, ln in enumerate(lines)
        if ln.startswith("def _err(msg: str, status: int = 400)")
    )
    # Тело — до первой следующей строки нулевого отступа. Границу по длине
    # ставить нельзя: дописанный комментарий молча выносит проверку за кадр.
    end = next(
        (i for i in range(start + 1, len(lines))
         if lines[i].strip() and not lines[i][0].isspace()),
        len(lines),
    )
    body = "\n".join(lines[start:end])
    assert "_owner_ru(" in body, "в `_err` нет вызова `_owner_ru` — очистка мимо двери"
    assert body.index("_owner_ru(") < body.index('body = {"error"'), (
        "очистка после сборки тела — в ответ уйдёт неочищенный текст"
    )


def test_the_paywall_marker_survives_the_cleaning():
    """Пейволл ищется по слову «подписк»; очистка не должна его срезать."""
    r = _err("Требуется подписка Pro for this feature", 403)
    assert r.status == 403
    assert b"paywall" in r.body, r.body


def test_the_login_screen_does_not_show_a_raw_exception():
    """Поймал исключение и показал его владельцу — покажи по-русски.

    Проверяется СВОЙСТВО, а не число вызовов. Раньше здесь стоял пол
    «>= 10 вызовов `_accErr(errRu(`», и он покраснел на правке, которая
    экран УЛУЧШИЛА: два перехвата QR свели в общий `_accQrError`, где
    `errRu` вызывается один раз за двоих. Счётчик строк не умеет отличить
    «перестали переводить» от «перестали дублировать».

    Теперь перебираются сами перехваты: если в теле `catch (e)` поймаиная
    ошибка уходит владельцу, она обязана пройти через `errRu` — прямо или
    через помощника этого экрана, который переводит сам. В конце стоит
    пробник на заведомо сломанном перехвате: измеритель, который не видит
    даже его, сломан сам, и его «ничего не найдено» ничего не значит.
    """
    src = open("mini_app/screens/account_login.js", encoding="utf-8").read()
    raw = re.findall(r"_accErr\(\s*String\([^)]*\.message[^)]*\)", src)
    assert not raw, f"вход показывает сырой текст исключения: {len(raw)} мест"
    assert "errRu(" in src, "экран входа вообще перестал переводить ошибки"

    def _catch_sites(code: str) -> list[tuple[str, str]]:
        """(имя переменной, тело) для каждого `catch (имя) { … }`."""
        out = []
        for m in re.finditer(r"catch\s*\(\s*(\w+)\s*\)\s*\{", code):
            depth, j = 1, m.end()
            while j < len(code) and depth:
                depth += {"{": 1, "}": -1}.get(code[j], 0)
                j += 1
            out.append((m.group(1), code[m.end():j - 1]))
        return out

    def _func_body(code: str, name: str) -> str:
        i = code.find("function " + name + "(")
        if i < 0:
            return ""
        nxt = code.find("\nfunction ", i + 1)
        return code[i:nxt if nxt > 0 else len(code)]

    # Помощники экрана, которые переводят сами: передать им ошибку — законно.
    translating = {
        name for name in re.findall(r"function (_acc\w+)\(", src)
        if "errRu(" in _func_body(src, name)
    }
    assert "_accQrError" in translating, (
        "общий перехват QR перестал переводить ошибку — экран покажет "
        "владельцу английский текст с сервера")

    def _bad_sites(code: str, helpers: set[str]) -> list[str]:
        bad = []
        for var, body in _catch_sites(code):
            if var.startswith("_"):
                continue  # сознательно проглоченная ошибка, наружу не идёт
            for call in re.finditer(r"(_acc\w+)\s*\(([^;]*?)\)\s*[;)}]", body):
                fn, arg = call.group(1), call.group(2)
                if var not in re.findall(r"\w+", arg):
                    continue
                if "errRu(" in arg or fn in helpers:
                    continue
                bad.append(f"catch ({var}) → {fn}({arg.strip()[:60]})")
        return bad

    bad = _bad_sites(src, translating)
    assert not bad, (
        "перехват на экране входа отдаёт владельцу непереведённую ошибку:\n  "
        + "\n  ".join(bad))

    # Пробник на заведомо сломанном перехвате.
    probe = src + "\nasync function accProbe(){ try{ await x(); }\n" \
                  "catch(e){ _accErr(e); } }\n"
    assert _bad_sites(probe, translating), (
        "измеритель не видит даже заведомо сломанный перехват — его "
        "«ничего не найдено» ничего не доказывает")

def _json_error_doors():
    """Ответы, которые несут текст ошибки МИМО `_err` — у них своя дверь."""
    out = []
    for path in sorted(glob.glob("services/mini_app_*.py")):
        src = open(path, encoding="utf-8").read()
        for m in re.finditer(r"_json_resp\(\s*\{", src):
            i = m.end()
            depth, j = 1, i
            while j < len(src) and depth:
                if src[j] == "{":
                    depth += 1
                elif src[j] == "}":
                    depth -= 1
                j += 1
            arg = src[i : j - 1]
            if not re.search(r"""["'](?:error|message)["']\s*:""", arg):
                continue
            out.append((f"{path}:{src[: m.start()].count(chr(10)) + 1}", arg))
    return out


def test_a_door_past_err_still_speaks_russian():
    """`_err` — не единственный путь наружу; у обходных путей то же правило.

    Правило здесь по факту, а не по вызову: текст либо литерал (его писал
    автор, и он по-русски), либо выражение — тогда через `_owner_ru`.
    """
    doors = _json_error_doors()
    bad = []
    for where, arg in doors:
        for m in re.finditer(r"""["'](?:error|message)["']\s*:\s*(.{0,120})""", arg, re.S):
            # Литерал может быть собран в скобках и перенесён на строки —
            # снимаем обёртку, иначе проверка видит «(» и считает место
            # необъяснённым.
            val = re.sub(r"^[(\s]+", "", m.group(1))
            if re.match(r"""(?:f\s*)?["']|\{""", val):
                continue
            if "_owner_ru(" in val or "_err(" in val:
                continue
            bad.append(f"{where}: {val[:60]!r}")
    assert len(doors) >= 3, (
        f"обходных дверей на проверке всего {len(doors)} — сломан разбор, "
        "а не код"
    )
    assert not bad, f"текст наружу мимо `_err` и без очистки (дверей {len(doors)}): {bad}"


def test_a_protocol_marker_is_not_cleaned():
    """Мини-апп эти строки разбирает кодом, а не показывает человеку.

    «Not found» очистка как раз портила: ни одного служебного слова там нет,
    зато есть строчное латинское слово и ни одной кириллической буквы, —
    правило для текста без кириллицы срабатывало и подменяло маркер на
    «Операция не выполнена». В `_err` сейчас живёт только `Unauthorized`, но
    остальные разрешены соседней проверкой, то есть ждут первого автора.
    """
    from services.mini_app_api import PROTOCOL_MARKERS

    spoiled = [m for m in sorted(PROTOCOL_MARKERS) if _owner_ru(m) != m]
    assert not spoiled, f"маркер протокола переписан очисткой: {spoiled}"
    assert len(PROTOCOL_MARKERS) >= 5, (
        f"маркеров на проверке всего {len(PROTOCOL_MARKERS)} — список урезали"
    )


def test_the_two_rules_about_one_text_read_one_list():
    """Проверка маркеров и очистка не должны держать свои копии списка."""
    src = open(
        "tests/test_errors_the_owner_reads_are_russian.py", encoding="utf-8"
    ).read()
    assert "from services.mini_app_api import PROTOCOL_MARKERS" in src, (
        "соседняя проверка снова завела свой список маркеров — он разъедется"
    )
    assert not re.search(r"^PROTOCOL_MARKERS\s*=", src, re.M), (
        "в соседней проверке снова свой PROTOCOL_MARKERS"
    )
