"""Страница есть на сервере — значит её можно долистать с экрана.

Класс находок, закрытый этим сторожем, выглядел одинаково в четырёх местах:
ручка честно страничная (`LIMIT/OFFSET`, `total`, `_page_meta`), а экран
либо просил ОДНУ страницу и больше ничего, либо «долистывал» РОСТОМ предела
(`LIMIT += 200` и перезапрос). Второе хуже первого: `_list_limit` зажимает
предел потолком (100/500 у пользователей платформы, 50/300 у слепков ДНК), и
после потолка кнопка «Показать ещё · 500 из 900» продолжала обещать
остальных, а приносила ту же страницу. То есть интерфейс говорил неправду, а
четыреста пользователей (и слепки, и заявки на выплату, и цепочки
автопостинга) с экрана были недостижимы вовсе.

Правило: если обработчик отдаёт постраничный ответ, вызов с фронта обязан
нести `offset` — тогда долистывание упирается только в размер данных.

Измеритель читает ВЕСЬ фронт (`mini_app/index.html` и `mini_app/**/*.js`, а
не только `screens/`): ранняя версия пробника, читавшая каталог экранов,
объявила «без двери» живой постраничный каталог облака из
`mini_app/cloud_catalog.js`.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Ручки, у которых постраничности с фронта нет по делу. Каждая — с причиной.
ALLOWED = {
    # Ручка намеренно без двери: экран «Пульс парка» удалён как дубль списка
    # аккаунтов, ручка оставлена (ею пользуются снаружи мини-аппа).
    "/api/miniapp/fleet/pulse",
    # `has_more` здесь — честное признание ПОТОЛКА сводки сбоев, а не
    # страница: смещения у ручки нет, и экран прямо пишет про потолок.
    "/api/miniapp/operations/failures",
    # Подборщик повторяемых операций: DISTINCT ON с заведомым потолком,
    # `total=None` когда упёрлись. Это не список, а короткая подсказка.
    "/api/miniapp/planner/candidates",
    # Карта сети отдаёт ДВА вида узлов в одном ответе (каналы и боты), у
    # каждого свой предел — общего смещения у такого ответа нет. Итоги по
    # каждому виду ручка называет честно, и экран их печатает.
    "/api/miniapp/topology/nodes",
    # Поиск по своему отдаёт РАЗДЕЛЫ в одном ответе (контакты, боты, сделки…),
    # у каждого свой предел — общего смещения у такого ответа нет. Каждый
    # раздел называет свой итог, и кнопка «Ещё N — открыть раздел» уводит на
    # полный постраничный экран этого раздела (`_FM_MORE` в
    # mini_app/screens/find_mine.js).
    "/api/miniapp/find",
    # Сводка прогрева — пять строк НАД списком операций, а не список: смещения
    # ей не надо, но остаток она называет и тапом открывает ходы прогрева
    # целиком (renderWarmupSummary в mini_app/queue_notifications_view.js).
    "/api/miniapp/operations/warmup_sessions",
}

# Окно поиска `offset` вокруг адреса. 1500, а не 600: в
# `mini_app/bot_catalog_search.js` путь объявлен константой в начале файла, а
# страница просится полутора тысячами знаков ниже (`load(offset = 0)`) —
# узкое окно объявляло живой постраничный каталог ботов «без смещения».
_WINDOW = 1500


def _front() -> str:
    parts = [(ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")]
    for js in sorted((ROOT / "mini_app").rglob("*.js")):
        parts.append(js.read_text(encoding="utf-8"))
    return "\n".join(parts)


def _paged_routes() -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for f in sorted((ROOT / "services").glob("mini_app*.py")):
        src = f.read_text(encoding="utf-8")
        defs = [(m.group(1), m.start()) for m in re.finditer(r"def (\w+)\(request", src)]
        bodies: dict[str, str] = {}
        for i, (name, pos) in enumerate(defs):
            end = defs[i + 1][1] if i + 1 < len(defs) else len(src)
            bodies[name] = src[pos:end]
        for m in re.finditer(r"add_(?:get|post)\(\s*[\"']([^\"']+)[\"']\s*,\s*([\w.]+)", src):
            body = bodies.get(m.group(2).split(".")[-1], "")
            if "_page_meta" in body:
                out.append((f.name, m.group(1), m.group(2).split(".")[-1]))
    return out


def _doorless_pages(front: str) -> list[str]:
    bad = []
    for _f, path, _h in _paged_routes():
        if path in ALLOWED:
            continue
        base = path.split("{")[0].rstrip("/")
        spots = [mm.start() for mm in re.finditer(re.escape(base), front)]
        if not spots:
            bad.append(path + " (нет вызова во фронте)")
            continue
        if not any("offset" in front[max(0, i - 200):i + _WINDOW] for i in spots):
            bad.append(path + " (вызов без offset)")
    return bad


def test_every_paged_route_is_paged_from_the_screen():
    bad = _doorless_pages(_front())
    assert not bad, "постраничную ручку с экрана не долистать: " + "; ".join(sorted(bad))


def test_the_measurer_sees_a_healthy_example():
    """Контроль на заведомо живом примере: журнал нарушений долистывается.

    Экран «Безопасность» просит `limit=50&offset=` и копит строки — значит
    измеритель, объявляющий его бездверным, сломан сам.
    """
    paths = {p for _f, p, _h in _paged_routes()}
    assert "/api/miniapp/admin/security" in paths, "подборщик страничных ручек ослеп"
    assert len(paths) > 40, f"страничных ручек найдено всего {len(paths)} — измеритель ослеп"
    assert not [b for b in _doorless_pages(_front()) if "admin/security" in b]


def test_a_screen_that_asks_for_one_page_reddens():
    """Пробник: вызов без смещения обязан попадать в находки."""
    fake = "api('/api/miniapp/admin/users?limit=' + N + '&q=' + q)"
    assert [b for b in _doorless_pages(fake) if "admin/users" in b]


def test_the_fixed_screens_do_not_grow_the_limit_again():
    """Растущий предел — не долистывание: он упирается в потолок ручки."""
    front = _front()
    for dead in ("ADM_USERS_LIMIT", "ECO_DNA_LIMIT",
                 "GIFT_RECIPS_LIMIT", "CROSSPOST_LIMIT"):
        assert dead not in front, f"{dead} вернулся: предел снова растят вместо смещения"
    # Дословную строку вызова не пиним: предел бывает и переменной
    # (`ADM_USERS_PAGE`), и это по-прежнему честное смещение. Проверяем ровно
    # то, что важно — у каждого из починенных экранов вызов несёт `offset`.
    for base in ("/api/miniapp/admin/users",
                 "/api/miniapp/ecosystem_dna",
                 "/api/miniapp/referral/payouts",
                 "/api/miniapp/channels/autoposts",
                 "/api/miniapp/gifts/recipients",
                 "/api/miniapp/crosspost/links"):
        spots = [mm.start() for mm in re.finditer(re.escape(base), front)]
        assert spots, f"вызов исчез с фронта: {base}"
        assert any("offset" in front[max(0, i - 200):i + _WINDOW] for i in spots), (
            f"экран перестал долистывать смещением: {base}")
