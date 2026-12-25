"""Ручка без двери: бэкенд есть, а нажать его нечем.

Порода, которая в этом проекте повторялась не раз: ручку и экран добавляют
РАЗНЫМИ коммитами, бэкенд приезжает, экран — нет. Старый случай записан прямо
в докстринге `tests/test_ranking_screen_wired.py`: «HTML + бэкенд
/api/miniapp/ranking/* добавили одним коммитом, но JS-функции не написали →
клик по тайлу ничего не делал». Обратная половина той же беды — ручка, которую
не зовёт никто, — храповика не имела: она не падает, не краснеет и выглядит
работающей функцией в списке маршрутов.

Цена не в мёртвом коде, а в том, что он ВРЁТ. Я сам на этом попался в тот же
день: оправдал потолок в `tg_cloud.list_files` тем, что «с фронта
/api/miniapp/cloud/list не зовут» — такого пути нет вовсе, настоящий
/api/miniapp/cloud/files, и экран облака его зовёт. Двести первый файл облака
был недостижим ровно потому, что я поверил угаданному пути вместо проверки.

Правило держит число таких ручек невозрастающим и требует вычёркивать из
реестра ту, у которой дверь появилась: иначе реестр перестаёт что-либо
означать (ту же анти-гниль сосед поставил своему списку исключений потолка).

ЧТО СЧИТАЕТСЯ ДВЕРЬЮ. Упоминание пути в исходнике мини-аппа
(`mini_app/index.html` плюс `mini_app/screens/*.js`) — и префикса до первой
`{`, И хвоста после последней `}`.

Хвост добавлен 29.11.2026, потому что без него мерка была слепа к целому
семейству: у `/api/miniapp/physics/{account_id}/telemetry` префикс
`/api/miniapp/physics` на фронте есть (его зовёт сам список риска), и ручка
считалась достижимой, хотя `telemetry` не упоминался НИГДЕ — телеметрия
аккаунта за сутки была написана, заскоуплена по владельцу и недоступна.
Пробник на всём слое дал ровно три находки (не десятки — значит мерка не
сломана): эта плюс две, где хвост собирается из переменной, и те перечислены
в `_ASSEMBLED_TAILS`.

Сначала я обосновал это тем, что «фронт зовёт ручки через `api('<путь>'...)`, и
путь там написан буквально». Проверил — неправда: из 746 вызовов `api()` 38
получают путь не литералом, а из сборщиков (`_chQuery`, `_bcastQuery`,
`_opsQuery` и прочих). Мерка всё равно верна, но по другой причине: она ищет
путь по ВСЕМУ исходнику, а не по тексту вызова, и литерал внутри сборщика
находит так же. Настоящее условие — чтобы путь нигде не собирался из префикса и
переменной (`'/api/miniapp/' + kind`): такой вызов дверь бы открыл, а мерка его
не увидела бы. Этого в слое нет, и на это есть проверка ниже, а не обещание.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Ручки, у которых двери нет СЕЙЧАС. Список не оправдание, а опись: он
# фиксирует долг и не даёт ему расти. Причина у каждой записи своя и стоит
# рядом с ней; групповые пояснения, описывавшие полсотни записей разом,
# устарели раньше самих записей и удалены 29.11.2026 — опись в девять строк
# объясняется построчно.
_KNOWN_DOORLESS = frozenset({
    # 29.11.2026 опись сократилась с девяти путей до двух: шесть удалены
    # (my_activity, workflow/create, три GET-среза рейтинга и алиас
    # ranking/track) — каждый был беднее живого пути рядом, и ни один экран
    # не звал их ни разу за всю историю репозитория. Удалять, а не держать
    # «на будущее»: удобный мёртвый дубль ждёт, пока агент выберет его
    # вместо живого — так в этом продукте уже уходили данные при слиянии
    # контактов. Сторож на их отсутствие —
    # tests/test_the_poorer_duplicate_does_not_come_back.py.
    # Пометить облачный тариф оплаченным: платёж подтверждает сервер, с экрана
    # такой переключатель был бы бесплатным «включить платное».
    "/api/miniapp/cloud/set-paid",
    # Отдельный список пульса удалён по запросу владельца: состояние и причина
    # уже приходят в accounts.verdict и показаны в единственном списке.
    # API оставлен для совместимости с ранее загруженной мини-апп; возвращать
    # вторую кнопку/второй список ради него не нужно.
    "/api/miniapp/fleet/pulse",
    # Совместимость со старой Mini App: генерация обложки теперь отвечает
    # 503 после проверки владельца, до чтения черновика или обращения к ИИ.
    # Новая Mini App показывает причину недоступности без вызова. Убрать
    # запись при появлении безопасной локальной генерации; договор проверяют
    # test_community_cover_privacy_route и test_community_cover_privacy_dom.
    "/api/miniapp/cb/community/{cid}/ai/draft/{did}/cover",
    # Telegram-native ИИ также внешняя модель: старые клиенты получают 503
    # после проверки авторизации/owner_id, до чтения тела и истории. UI
    # показывает причину без передачи текста; тесты telegram_ai_compose.
    # Удалить записи при реализации безопасной локальной обработки.
    "/api/miniapp/inbox/{peer_user_id}/telegram-compose",
    "/api/miniapp/vault/chat/{chat_id}/telegram-compose",
    # Mimvox: адрес в настройках не доказывает изолированную локальную модель.
    # Старые клиенты получают честный статус или 503 до чтения тела;
    # новый экран объясняет отказ без сетевого запроса и копирования черновика.
    "/api/miniapp/mimvox",
    "/api/miniapp/mimvox/speech",
    # 06.12.2026: запись про stop_accounts убрана — вкладка «Исполнители» на
    # экране одной операции собрана, кнопка «Снять отмеченные с операции»
    # зовёт эту ручку. Протухшую запись держит сторож ниже.
})

# Хвост пути, который фронт собирает из переменной: дверь есть, литерала с
# хвостом в исходнике нет. Перечисляется поимённо и с местом вызова — чтобы
# «собирается» не стало универсальным оправданием для любой мёртвой ручки.
_ASSEMBLED_TAILS = frozenset({
    # screens/va_admin.js, vaDraftAct:
    #   api('/api/miniapp/va/drafts/' + id + '/' + action, …)
    # где action — publish | reject | regenerate, и все три кнопки на экране
    # есть (_vaDraftButtons, vaDraftWhy).
    "/api/miniapp/va/drafts/{did}/regenerate",
    # index.html, saveAccEditor:
    #   api('/api/miniapp/account/' + id + '/' + kind, {method:'POST'})
    # где kind — meta | note | tags, и форма каждого вида на экране есть
    # (openAccMeta/submitAccMeta, openAccNote, теги аккаунта).
    "/api/miniapp/account/{acc_id}/meta",
})


def _front_source() -> str:
    app = ROOT / "mini_app"
    scripts = sorted([*app.glob("*.js"), *(app / "screens").glob("*.js")])
    return "\n".join(p.read_text(encoding="utf-8") for p in [app / "index.html", *scripts])


def _miniapp_paths() -> list[str]:
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(
        encoding="utf-8")
    out = set()
    for line in snap.split("\n"):
        if not line.startswith(("GET ", "POST ", "PUT ", "DELETE ", "PATCH ")):
            continue
        path = line.split(" ", 1)[1].strip()
        if path.split("{")[0].rstrip("/").startswith("/api/miniapp"):
            out.add(path)
    return sorted(out)


def _tail(path: str) -> str:
    """Хвост пути после последней `}` — то, что отличает ручку от соседей."""
    return path.rsplit("}", 1)[1] if "}" in path else ""


def _assembled_from_prefix(path: str, front: str) -> bool:
    """Дверь, собранная из префикса и ИМЕНИ ручки.

    `api('/api/miniapp/bots/' + endpoint, …)` и
    `api('/api/miniapp/account/' + id + '/' + kind, …)` — настоящие двери,
    которых мерка «путь написан буквально» не видит. Докстринг файла раньше
    утверждал, что такого в слое нет; теперь есть, и обещание заменено
    проверкой.

    Требуем ОБА признака, иначе проверка выродится в «последний сегмент
    где-нибудь встречается»:
      * фронт действительно склеивает путь под этим префиксом
        (`'<префикс>/'+`), и
      * имя ручки стоит во фронте строковым литералом.
    """
    head, _, last = path.rpartition("/")
    if not last or "{" in last or "}" in last or "{" in head:
        return False
    flat = front.replace(" ", "")
    glued = (f"'{head}/'+" in flat or f'"{head}/"+' in flat
             or f"'{head}/'}}" in flat or f"`{head}/" in flat)
    named = f"'{last}'" in flat or f'"{last}"' in flat or f"`{last}`" in flat
    return glued and named


# ПОДСТРОКА — НЕ ВЫЗОВ. Префикс ручки искался обычным `in`, а путь одной ручки
# бывает началом пути другой: `/api/miniapp/sales/order` — это начало живого
# `/api/miniapp/sales/orders`. Поэтому правка заказа (PATCH .../order/{oid}) всю
# жизнь считалась достижимой, хотя её не звал ни один экран: бот принимал
# заказы, а владелец мог только смотреть. Требуем, чтобы сразу за префиксом шёл
# разделитель, а не продолжение слова.
def _prefix_called(prefix: str, front: str) -> bool:
    return re.search(re.escape(prefix) + r"(?![A-Za-z0-9_-])", front) is not None


def _doorless(front: str | None = None) -> list[str]:
    front = _front_source() if front is None else front
    out = []
    for p in _miniapp_paths():
        if not _prefix_called(p.split("{")[0].rstrip("/"), front):
            if _assembled_from_prefix(p, front):
                continue
            out.append(p)
            continue
        if p in _ASSEMBLED_TAILS:
            continue
        t = _tail(p)
        if t not in ("", "/") and t not in front:
            if _assembled_from_prefix(p, front):
                continue
            out.append(p)
    return out


def test_an_assembled_door_needs_both_halves():
    """Пробник самой послабки: одного признака не хватает.

    Иначе любая ручка, чьё последнее слово где-то встречается в кавычках,
    объявлялась бы достижимой.
    """
    glued_only = "api('/api/miniapp/bots/' + endpoint)"
    assert not _assembled_from_prefix("/api/miniapp/bots/nosuchname", glued_only)
    named_only = "const kind = 'profile_preview';"
    assert not _assembled_from_prefix("/api/miniapp/bots/profile_preview",
                                      named_only)
    both = glued_only + named_only
    assert _assembled_from_prefix("/api/miniapp/bots/profile_preview", both)
    # и живой фронт: сборка, которую я прочитал глазами.
    # 14.12.2026: предпросмотр профиля ботов из этого пробника убран — он
    # БОЛЬШЕ НЕ собирается, `screens/bots_list.js` зовёт его полным литералом
    # (`start('/api/miniapp/bots/profile_preview')`). Пробник на живом коде
    # обязан называть живую форму, иначе краснеет на здоровом коде, и проверять
    # нечего. Прямой вызов сторожит общая мерка (`test_the_measure_sees_a_door_
    # and_its_absence`), а послабку — синтетика выше.
    front = _front_source()
    assert _prefix_called("/api/miniapp/bots/profile_preview", front), (
        "предпросмотр профиля ботов зовётся полным литералом из "
        "screens/bots_list.js")
    assert "/api/miniapp/account/{acc_id}/meta" in _ASSEMBLED_TAILS, (
        "правка метки аккаунта зовётся из saveAccEditor сборкой из префикса")


# ── Мерка видит оба случая ──────────────────────────────────────────────────

def test_the_measure_sees_a_door_and_its_absence():
    paths = _miniapp_paths()
    assert len(paths) >= 300, f"путей мини-аппа найдено {len(paths)}"
    front = _front_source()
    assert len(front) > 500_000, "исходник фронта не прочитан целиком"
    # живой путь, который фронт точно зовёт
    assert "/api/miniapp/cloud/files" in front
    assert "/api/miniapp/cloud/files" not in _doorless()
    # и путь, которого на фронте нет. Пример берём из самой описи, а не
    # вписываем именем: 29.11.2026 этим примером был /api/miniapp/sys_health,
    # он получил дверь на экране «Диагностика» — и пробник покраснел на
    # улучшении продукта вместо того, чтобы проверять мерку.
    assert _KNOWN_DOORLESS, "опись пуста — пробник не на чем проверить"
    sample = sorted(_KNOWN_DOORLESS)[0]
    assert sample in _doorless(), (
        f"{sample} из описи мерка дверью не считает — разбор сломан")


def test_the_known_doorless_list_has_no_stale_entries():
    """Опись — долг, а не вечный список исключений.

    Путь, которому дверь уже сделали, из описи обязан уйти: иначе она растёт
    только вверх, и однажды под её прикрытием окажется ручка, у которой двери
    нет. Проверено 06.12.2026 на `stop_accounts`: дверь появилась кругом
    раньше, запись осталась.
    """
    stale = sorted(p for p in _KNOWN_DOORLESS if p not in _doorless())
    assert not stale, (
        "у этих путей дверь уже есть — уберите их из описи: "
        + ", ".join(stale))


def test_a_guessed_path_is_not_a_door():
    """Ровно та ошибка, на которой я попался: путь, которого нет в роутере.

    `/api/miniapp/cloud/list` не зарегистрирован — значит и в описи его быть
    не может, а «двери нет» про него ничего не значит.
    """
    assert "/api/miniapp/cloud/list" not in _miniapp_paths()


def test_no_path_is_assembled_from_the_prefix():
    """Условие, на котором мерка держится, проверяется, а не обещается.

    Путь, собранный из префикса и переменной, был бы дверью, которой мерка не
    видит, — и тогда живая ручка попала бы в опись долга.
    """
    front = _front_source()
    bad = re.findall(r"""['"`]/api/miniapp/?['"`]\s*\+|`/api/miniapp/\$\{""", front)
    assert not bad, (
        f"путь собирается из префикса и переменной ({len(bad)} мест): мерка "
        "двери по такому вызову не найдёт")


def test_the_measure_reads_paths_built_inside_helpers():
    """Сборщик пути — такая же дверь: литерал лежит в его теле.

    Экран каналов зовёт `api(_chQuery(0))`, и `/api/miniapp/channels` написан
    внутри `_chQuery`. Если бы мерка смотрела только на текст вызова `api()`,
    живое семейство каналов оказалось бы «без двери».
    """
    front = _front_source()
    assert "_chQuery" in front
    assert "/api/miniapp/channels" in front
    assert "/api/miniapp/channels" not in [
        p.split("{")[0].rstrip("/") for p in _doorless()]


# ── Собственно правило ─────────────────────────────────────────────────────

def test_no_new_route_arrives_without_a_door():
    new = sorted(set(_doorless()) - _KNOWN_DOORLESS)
    assert not new, (
        "у этих ручек нет вызова с фронта — бэкенд приехал, а нажать его "
        "нечем. Либо достройте экран, либо внесите путь в _KNOWN_DOORLESS с "
        "причиной:\n  " + "\n  ".join(new))


def test_a_route_that_got_a_door_leaves_the_registry():
    """Анти-гниль: опись, в которой есть уже живые ручки, перестаёт означать
    долг — и следующая мёртвая ручка затеряется среди них."""
    alive = sorted(_KNOWN_DOORLESS - set(_doorless()))
    assert not alive, (
        "у этих ручек дверь уже есть — вычеркните их из _KNOWN_DOORLESS:\n  "
        + "\n  ".join(alive))


def test_the_registry_names_only_registered_routes():
    """Путь, которого нет в роутере, в описи долга не имеет смысла: он не
    ручка, а опечатка, и его «дверь» не появится никогда."""
    paths = set(_miniapp_paths())
    ghosts = sorted(p for p in _KNOWN_DOORLESS if p not in paths)
    assert not ghosts, (
        "в _KNOWN_DOORLESS пути, которых нет среди зарегистрированных "
        "маршрутов:\n  " + "\n  ".join(ghosts))


def test_the_measure_sees_a_tail_that_is_missing():
    """Половина мерки, добавленная 29.11.2026, проверяется на обоих исходах.

    Без неё `/api/miniapp/physics/{account_id}/telemetry` считался
    достижимым: префикс семейства на фронте есть, а слова `telemetry` не было
    нигде.
    """
    paths = _miniapp_paths()
    sample = next((p for p in paths
                   if _tail(p) not in ("", "/") and p not in _ASSEMBLED_TAILS), None)
    assert sample, "параметрических путей с хвостом в слое нет — пробник пуст"
    # есть префикс, но нет хвоста → дверь не найдена
    only_prefix = sample.split("{")[0].rstrip("/")
    assert sample in _doorless("api('" + only_prefix + "/42')")
    # есть и префикс, и хвост → дверь найдена
    assert sample not in _doorless(
        "api('" + only_prefix + "/' + id + '" + _tail(sample) + "')")


def test_assembled_tails_registry_is_not_rotting():
    """Список собираемых хвостов — опись, а не оправдание.

    Каждая запись обязана быть зарегистрированным маршрутом И обязана быть
    нужной: если ПУТЬ появился в исходнике литералом, запись лишняя.

    14.12.2026: «лишняя» искалась одним хвостом (`_tail(p) in front`), а хвост
    — это обычное слово вроде `/meta`. Слияние с канонной веткой принесло
    `api('/api/miniapp/farm/meta', …)`, и запись про метку аккаунта объявилась
    лишней, хотя `saveAccEditor` по-прежнему собирает свой путь из префикса.
    Это ровно случай «правится измеритель, а не код» из CLAUDE.md: литералом
    считается путь, у которого в ОДНОЙ строке-литерале стоят и префикс записи,
    и её хвост, а не любое совпадение хвоста где угодно во фронте.
    """
    paths = set(_miniapp_paths())
    ghosts = sorted(p for p in _ASSEMBLED_TAILS if p not in paths)
    assert not ghosts, ("в _ASSEMBLED_TAILS пути, которых нет среди маршрутов:"
                        "\n  " + "\n  ".join(ghosts))
    front = _front_source()

    def _called_as_one_literal(path: str) -> bool:
        pref, tail = path.split("{")[0], _tail(path)
        if not tail:
            return False
        q = "['\"`]"
        return bool(re.search(q + re.escape(pref) + "[^'\"`]*?" + re.escape(tail)
                              + q, front))

    useless = sorted(p for p in _ASSEMBLED_TAILS if _called_as_one_literal(p))
    assert not useless, ("хвост этих путей есть на фронте литералом — запись в "
                         "_ASSEMBLED_TAILS больше ничего не прикрывает:\n  "
                         + "\n  ".join(useless))
    # И у каждой записи на фронте обязан быть виден сам сборщик: префикс с `+`.
    for p in sorted(_ASSEMBLED_TAILS):
        pref = p.split("{")[0]
        assert pref + "' +" in front or pref + '" +' in front, (
            f"{p}: сборщика пути `{pref}' + …` на фронте не видно — "
            "значит дверь не собирается, а отсутствует")
