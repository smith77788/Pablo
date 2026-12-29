"""Бюджет размера мини-аппа по слоям (решение владельца 16.12.2026).

ЗАЧЕМ. До разбора монолита весь код мини-аппа мерился ОДНИМ числом —
«index.html + все screens/*.js после gzip меньше 999 КБ». Каждый новый экран
упирался в этот потолок, и его поднимали на 1–3 КБ десятки раз
(история — в tests/test_miniapp_minify.py). Хуже того, общий потолок наказывал
за модульность: функция, вынесенная из index.html в отдельный файл, сжимается
отдельно и стоит дороже, чем внутри одного большого скрипта, хотя человек
скачивает её только при открытии своего экрана (ленивая загрузка,
services/miniapp_lazy.py).

Теперь бюджет — по слоям, и у каждого слоя свой смысл:

1. ПЕРВОЕ ОТКРЫТИЕ — то, что человек реально ждёт. Потолок не менялся,
   его стережёт tests/test_miniapp_lazy.py::test_first_open_budget.
2. МОНОЛИТ index.html — только худеет (храповик, как deploy/monolith_sizes.json
   для db.py и хендлеров). Новый код в него не добавляется: он идёт в модуль.
   Похудел — `--shrink-baseline` записывает меньшее число.
3. МОДУЛИ screens/*.js — у каждого свой записанный потолок. Рост модуля —
   правка ОДНОЙ строки бюджета в том же коммите, видная в диффе рядом с кодом,
   а не подъём общего числа «на всех». Новый модуль записывается в бюджет
   явно и не больше `new_module_max`.
4. СУММА слоёв — под общим потолком `total`. Это контроль сверху: подъём
   потолка модуля, который не влезает в сумму, требует поднять и её, то есть
   решение остаётся видимым.

Все числа — байты gzip ровно тем кодом, которым отдаёт сервер
(services/miniapp_minify + services/miniapp_gzip).

Запуск:
    python deploy/scripts/miniapp_layer_budget.py                  # проверка, таблица
    python deploy/scripts/miniapp_layer_budget.py --shrink-baseline  # записать похудевшее
    python deploy/scripts/miniapp_layer_budget.py --add screens/x.js  # записать новый модуль
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections.abc import Mapping

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP = os.path.join(PROJECT, "mini_app")
BUDGET = os.path.join(PROJECT, "deploy", "miniapp_budget.json")
INDEX = "index.html"
# Допуск на отметки версий `?v=<хэш>`, которые сервер вписывает в ссылки
# страницы на свои скрипты и стили (services/miniapp_assets.stamp_versions):
# их меряют тесты отдачи, а в исходнике их нет. Замер 16.12.2026 — меньше
# килобайта gzip на ~120 ссылок; допуск вдвое.
STAMP_SLACK = 2048

if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)


def measure_file(rel: str, root: str = APP) -> int:
    """Байты gzip одного слоя так, как его отдаёт сервер."""
    from services import miniapp_gzip
    from services import miniapp_minify as mm

    with open(os.path.join(root, rel), encoding="utf-8") as f:
        src = f.read()
    if rel == INDEX:
        return len(miniapp_gzip.full_page(root, mm.minify_html(src).encode(), stamped=False))
    return len(miniapp_gzip.static_asset(os.path.join(root, rel), mm.strip_js(src).encode()))


def modules(root: str = APP) -> list[str]:
    return sorted("screens/" + os.path.basename(p)
                  for p in glob.glob(os.path.join(root, "screens", "*.js")))


def measure(root: str | None = None) -> dict[str, int]:
    # Default is the same build-time representation deployed by Docker, not
    # a new measurement unit or a lower-fidelity estimate. Explicit roots
    # remain directly measurable, including the production image smoke probe.
    if root is None:
        import tempfile
        from pathlib import Path
        from deploy.scripts.miniapp_compact import build
        with tempfile.TemporaryDirectory(prefix="miniapp-budget-") as target:
            artifact = Path(target) / 'mini_app'
            build(Path(APP), artifact)
            return measure(str(artifact))
    out = {INDEX: measure_file(INDEX, root)}
    for rel in modules(root):
        out[rel] = measure_file(rel, root)
    return out


def load(path: str = BUDGET) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def check(sizes: Mapping[str, int], budget: Mapping, *, index_slack: int = 0) -> list[str]:
    """Нарушения бюджета по-русски; пустой список — всё в рамках.

    index_slack — допуск на отметки версий `?v=…`, которые сервер вписывает в
    страницу (их меряют тесты отдачи, а не этот скрипт).
    """
    bad: list[str] = []
    mods: Mapping[str, int] = budget["modules"]
    idx = sizes.get(INDEX)
    if idx is not None and idx > budget["index_html"] + index_slack:
        bad.append(f"index.html: {idx} Б gzip больше записанных {budget['index_html']} Б — "
                   "монолит только худеет, новый код выносится в модуль screens/*.js")
    for rel, n in sorted(sizes.items()):
        if rel == INDEX:
            continue
        if rel not in mods:
            bad.append(f"{rel}: модуля нет в бюджете ({n} Б gzip). Запишите его: "
                       f"python deploy/scripts/miniapp_layer_budget.py --add {rel}")
            continue
        if n > mods[rel]:
            bad.append(f"{rel}: {n} Б gzip больше потолка модуля {mods[rel]} Б")
    for rel in sorted(set(mods) - set(sizes)):
        bad.append(f"{rel}: записан в бюджете, но файла нет — удалите строку")
    total = sum(sizes.values())
    if total > budget["total"] + index_slack:
        bad.append(f"сумма слоёв {total} Б gzip больше общего потолка {budget['total']} Б")
    return bad


def _save(budget: Mapping, path: str = BUDGET) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(budget, f, ensure_ascii=False, indent=1, sort_keys=False)
        f.write("\n")


def shrink(sizes: Mapping[str, int], budget: Mapping) -> dict:
    """Записать похудевшие слои. Поднять потолок этот путь не умеет намеренно."""
    out = json.loads(json.dumps(budget))
    out["index_html"] = min(out["index_html"], sizes[INDEX])
    return out


def add_module(rel: str, sizes: Mapping[str, int], budget: Mapping) -> dict:
    out = json.loads(json.dumps(budget))
    if rel in out["modules"]:
        raise SystemExit(f"{rel} уже записан")
    n = sizes.get(rel)
    if n is None:
        raise SystemExit(f"{rel}: файла нет")
    if n > out["new_module_max"]:
        raise SystemExit(f"{rel}: {n} Б gzip больше потолка нового модуля {out['new_module_max']} Б — "
                         "разделите модуль")
    out["modules"][rel] = n + out["module_headroom"]
    out["modules"] = dict(sorted(out["modules"].items()))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--shrink-baseline", action="store_true")
    ap.add_argument("--add", metavar="screens/x.js")
    ap.add_argument("--served-root", help="Measure an already built static directory (read-only)")
    args = ap.parse_args(argv)
    if args.served_root and (args.add or args.shrink_baseline):
        ap.error("--served-root only measures the packaged artifact")
    sizes = measure(args.served_root)
    budget = load()
    if args.add:
        _save(add_module(args.add, sizes, budget))
        print(f"записан {args.add}")
        return 0
    if args.shrink_baseline:
        _save(shrink(sizes, budget))
        print("записаны похудевшие слои")
        return 0
    for rel, n in sorted(sizes.items(), key=lambda kv: -kv[1]):
        cap = budget["index_html"] if rel == INDEX else budget["modules"].get(rel, "—")
        print(f"{n:>8} / {cap!s:>8}  {rel}")
    print(f"{sum(sizes.values()):>8} / {budget['total']:>8}  сумма слоёв")
    bad = check(sizes, budget)
    for line in bad:
        print("НАРУШЕНИЕ:", line)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
