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
    # Заявка на канал из «фабрики каналов»: экран фабрики заводит каналы сам,
    # через операцию, а эта ручка — заявка на модерацию, которой в продукте
    # нет ни одного шага. Решение «строить или удалить» за владельцем.
    "/api/miniapp/channel_factory/submit",
    # Пометить облачный тариф оплаченным: платёж подтверждает сервер, с экрана
    # такой переключатель был бы бесплатным «включить платное».
    "/api/miniapp/cloud/set-paid",
    # Журнал действий команды — у владельца платформы, не у владельца кабинета.
    "/api/miniapp/team/audit",
    # Отдельный список пульса удалён по запросу владельца: состояние и причина
    # уже приходят в accounts.verdict и показаны в единственном списке.
    # API оставлен для совместимости с ранее загруженной мини-апп; возвращать
    # вторую кнопку/второй список ради него не нужно.
    "/api/miniapp/fleet/pulse",
    # Замер времени «от постановки до финала» по сводке владельца
    # (services/mini_app_operation_timing.py). Бэкенд приехал раньше экрана
    # сознательно — ручка названа в своём докстринге «API candidate», отдаёт
    # только агрегаты и ни одного id. До 06.12.2026 её не видел ни один
    # сторож: путь регистрировался КОНСТАНТОЙ `PATH`, а сторожа слоя читают
    # исходник регуляркой `add_get("…"`. Путь выпрямлен в литерал, поэтому
    # ручка наконец попала и в слепок, и сюда.
    "/api/miniapp/operation_timing",
    # Снять отдельные аккаунты с идущей операции (operation_bus.stop_accounts,
    # 01.12.2026). Кнопку ставит экран одной операции (вкладка «Исполнители»),
    # который собирается отдельным кругом поверх op_status.lifecycle_state;
    # ручка приехала раньше экрана, чтобы он звал готовую дверь.
})

# Хвост пути, который фронт собирает из переменной: дверь есть, литерала с
# хвостом в исходнике нет. Перечисляется поимённо и с местом вызова — чтобы
# «собирается» не стало универсальным оправданием для любой мёртвой ручки.
_ASSEMBLED_TAILS = frozenset({
    # screens/va_admin.js, vaDraftAct:
    #   api('/api/miniapp/va/drafts/' + id + '/' + action, …)
    # где action — publish | reject | regenerate, и все три кнопки на экране
    # есть (_vaDraftButtons, vaDraftWhy).
    "/api/miniapp/va/drafts/{did}/reject",
    "/api/miniapp/va/drafts/{did}/regenerate",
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


def _doorless(front: str | None = None) -> list[str]:
    front = _front_source() if front is None else front
    out = []
    for p in _miniapp_paths():
        if p.split("{")[0].rstrip("/") not in front:
            out.append(p)
            continue
        if p in _ASSEMBLED_TAILS:
            continue
        t = _tail(p)
        if t not in ("", "/") and t not in front:
            out.append(p)
    return out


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
    import re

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
    нужной: если хвост появился в исходнике литералом, запись лишняя.
    """
    paths = set(_miniapp_paths())
    ghosts = sorted(p for p in _ASSEMBLED_TAILS if p not in paths)
    assert not ghosts, ("в _ASSEMBLED_TAILS пути, которых нет среди маршрутов:"
                        "\n  " + "\n  ".join(ghosts))
    front = _front_source()
    useless = sorted(p for p in _ASSEMBLED_TAILS if _tail(p) in front)
    assert not useless, ("хвост этих путей есть на фронте литералом — запись в "
                         "_ASSEMBLED_TAILS больше ничего не прикрывает:\n  "
                         + "\n  ".join(useless))
    # И у каждой записи на фронте обязан быть виден сам сборщик: префикс с `+`.
    for p in sorted(_ASSEMBLED_TAILS):
        pref = p.split("{")[0]
        assert pref + "' +" in front or pref + '" +' in front, (
            f"{p}: сборщика пути `{pref}' + …` на фронте не видно — "
            "значит дверь не собирается, а отсутствует")
