#!/usr/bin/env python3.12
"""Список функций мини-аппа, открывающих экран без аргументов — по одной в строку.

Нужен режиму `sweep` у `deploy/scripts/render_miniapp.mjs`: прежде он умел
проверять только пять вкладок, а экранов, которые открываются одним вызовом,
в приложении 114. Список строится из исходника, а не поддерживается руками:
руками он разошёлся бы с кодом ровно так же, как любая перепись по рукописному
списку (о чём в CLAUDE.md есть отдельный разбор).

Открывающей считается функция, в теле которой есть `push('s-…')` — именно так
мини-апп показывает экран.

Функции с обязательными аргументами (до четырёх) тоже идут в список — строкой
вида `имя|1` или `имя|1|1`. Обход пробует сначала с подставленными значениями,
а если экран не открылся — без них: единственный параметр у целого семейства
открывашек зовётся `keep` и означает «догрузить страницу, экран не открывать». Раньше их отбрасывали «нечем позвать вслепую», и обход показывал 111
экранов из 185: треть приложения не мерилась, а отчёт об этом молчал. Звать их
есть чем: заглушка отдаёт одни и те же данные на любой URL, так что экран
детали рисуется при любом id. Обход помечает такой вызов как пробный — если
функция упадёт на подставленном аргументе, это не находка, а просто непокрытый
экран, и он виден в строке охвата.

Формат строки: `имя[|1…][ s-экран]`. Хвост после пробела — экран, который
открывашка показывает своим `push`; обход засчитывает попытку, только когда на
виду оказался именно он.

Использование:
    python3.12 deploy/scripts/miniapp_screen_openers.py > /tmp/openers.txt
    node deploy/scripts/render_miniapp.mjs sweep /tmp/openers.txt
"""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2] / "mini_app"
_FN = re.compile(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)")
_PUSH = re.compile(r"push\(\s*['\"](s-[\w-]+)['\"]")


def _span(src: str, start: int) -> tuple[int, int] | None:
    """Границы тела функции: от её `{` до парной `}` включительно."""
    i = src.find("{", start)
    if i < 0:
        return None
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return i, j + 1
    return None


def _body(src: str, start: int) -> str | None:
    sp = _span(src, start)
    return src[sp[0]:sp[1]] if sp else None


def _params(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


#: Параметр с таким именем — НЕ идентификатор, а флаг «догрузить страницу,
#: экран не открывать». Подставить в него единицу значит попросить экран не
#: открывать; обход тогда падал на запасной вызов без аргументов, и экран
#: рисовался с пустым заголовком («← 💬 undefined»). Имя параметра — часть его
#: смысла, и подстановка по типу молча меняет вызов на другой.
_FLAGS = {"keep", "more", "inPlace", "refreshOnly"}

#: Параметр-ВАРИАНТ: он называет, ЧТО показать (вкладку, вид, срез), а не
#: какую запись. Единица в нём — не «какой-нибудь id», а несуществующий
#: вариант: `openAdminUserAssets(1)` ставил `ADM_UA_KIND = 1`, экран читал
#: `d[1]`, получал `undefined.length` и уходил в отчёт как «ОТВЕТИЛ ОШИБКОЙ» —
#: находка о заглушке, которой в приложении нет. Проверено прямо: тот же экран
#: в одиночном прогоне без аргумента открывается без единой находки.
_VARIANTS = {"kind", "tab", "status", "preset", "filter", "relType", "mode", "type"}

#: Открывашка, у которой id НЕ число. Карточка клиента CRM принимает UUID и
#: единицу отвергает сразу («обновите список клиентов»), поэтому экран не
#: открывался ни разу: в отчёте обхода он стоял в «не показано экранов», то
#: есть выглядел непокрытым из-за формы пробного значения, а не из-за экрана.
_PROBE_VALUE = {"openCrmClient": "00000000-0000-4000-8000-000000000001"}


def _wrapper(src: str, nested: str) -> tuple[str, str] | None:
    """Глобальная обёртка, через которую зовётся вложенная открывашка.

    Экран `s-mimvox` открывает `mvOpen` внутри фабрики `createMimvoxCore`:
    снаружи её имени нет, наружу она отдана ключом объекта (`{open: mvOpen}`),
    а зовут её одной строкой — `function openMimvox(text) { return
    mimvoxCore().open(text); }`. Обход звал саму фабрику, та ничего не
    показывала, и экран числился «открывашка не открыла свой экран», хотя
    открывашка просто была другой. Цепочку видно в исходнике, поэтому она
    выводится, а не ведётся руками: ключ по имени вложенной функции, затем
    однострочная обёртка с этим ключом. Поиск идёт по ТОМУ ЖЕ файлу: ключ
    `open` есть и у кошелька, и у Mimvox, и только файл различает их.
    """
    km = re.search(r"\b(\w+)\s*:\s*" + re.escape(nested) + r"\b", src)
    # Сокращённая запись `return {open, connect}` ключа не пишет вовсе: он равен
    # имени функции. Кошелёк отдан именно так, и без этой ветки его экран
    # оставался без открывашки.
    key = km.group(1) if km else nested
    wm = re.search(r"function\s+(\w+)\s*\(([^)]*)\)\s*\{\s*return\s+\w+\(\)"
                   r"\s*\.\s*" + re.escape(key) + r"\s*\(", src)
    return (wm.group(1), wm.group(2)) if wm else None


def _required(params: list[str]) -> list[str]:
    """Имена обязательных аргументов: со значением по умолчанию — не в счёт."""
    return [p for p in params if "=" not in p and not p.startswith("...")]


def openers() -> list[str]:
    files = [ROOT / "index.html"] + sorted((ROOT / "screens").glob("*.js"))
    out: list[str] = []
    for f in files:
        src = f.read_text(encoding="utf-8")
        found = []
        for m in _FN.finditer(src):
            sp = _span(src, m.end() - 1)
            if sp:
                found.append((m, sp))
        for m, (bs, be) in found:
            # Функция, объявленная ВНУТРИ другой, снаружи по имени не зовётся.
            # `open` из `createTonWalletCore` обход звал как глобальную: её нет,
            # вызов падал, и обход оставался на `s-home` — находка об экране,
            # которого в списке быть не должно.
            if any(o_bs < m.start() < o_be for o, (o_bs, o_be) in found if o is not m):
                body = src[bs:be]
                w = _wrapper(src, m.group(1)) if _PUSH.search(body) else None
                if w and not any(line.split("|")[0].split(" ")[0] == w[0] for line in out):
                    want = sorted(set(_PUSH.findall(body)))
                    need = _required(_params(w[1]))
                    while need and (need[-1] in _FLAGS or need[-1] in _VARIANTS):
                        need.pop()
                    call = w[0] + "|1" * len(need)
                    out.append(f"{call} {want[0]}" if len(want) == 1 else call)
                continue
            need = _required(_params(m.group(2)))
            if len(need) > 4:
                continue                      # чем заполнить пятый — неизвестно
            # `push` из ВЛОЖЕННОЙ функции — не push этой: фабрика
            # `createMimvoxCore` только создаёт замыкание, экран показывает
            # `mvEnsureScreen` внутри неё. Вызов фабрики ничего не открывает.
            own = src[bs:be]
            for o, (o_bs, o_be) in found:
                if o is not m and bs < o_bs < be:
                    own = own.replace(src[o_bs:o_be], "")
            want = sorted(set(_PUSH.findall(own)))
            if not want:
                continue
            # Хвостовые флаги не подставляем вовсе: пусть придут undefined.
            while need and (need[-1] in _FLAGS or need[-1] in _VARIANTS):
                need.pop()
            probe = _PROBE_VALUE.get(m.group(1), "1")
            call = m.group(1) + ("|" + probe) * len(need)
            # Имя экрана, который открывашка показывает СВОИМ `push`. Обход без
            # него засчитывал чужую работу: `openSalesManager(1)` с
            # подставленным id уходит сразу в редактор менеджера, экран
            # появился — значит «открылось», и `s-sales` оставался непокрытым,
            # хотя попытка числилась удачной. Знание ожидаемого экрана делает
            # числитель честным и заодно даёт обходу повод попробовать вызов
            # без аргументов, когда подставленный id увёл не туда.
            #
            # Если `push` в теле не один — экран зависит от данных, и обещать
            # обходу нечего: строка уходит без имени.
            out.append(f"{call} {want[0]}" if len(want) == 1 else call)
    return out


if __name__ == "__main__":
    names = openers()
    if not names:
        print("не найдено ни одной открывающей функции — сломан разбор, "
              "а не приложение", file=sys.stderr)
        raise SystemExit(2)
    print("\n".join(names))
