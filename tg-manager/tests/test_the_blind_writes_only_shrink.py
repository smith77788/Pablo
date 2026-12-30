"""Число записей, отвечающих «ok», не узнав результат, может только падать.

ЗАЧЕМ. `pool.execute("UPDATE …")` и `pool.execute("DELETE …")` не говорят
вызывающему, затронули ли они строку. Ручка, которая сразу за таким вызовом
отвечает `{"ok": true}`, обещает владельцу результат, которого могло не
быть: чужой объект, уже удалённый объект, разошедшееся условие. Экран на
такой ответ рисует «✅ Готово» и перезагружает список, где всё по-старому.

Часть таких записей безобидна (массовое действие возвращает настоящий
счётчик, владелец уже проверен выше, ноль строк — законный исход). Поэтому
сторож не запрещает их поимённо, а держит ПОТОЛОК: новая слепая запись
обязана вытеснить старую, иначе класс дефекта растёт.

Снижать потолок — тем же коммитом, что и исправление, иначе он перестаёт
сторожить.

Замысел 8 docs/INTENT.md.
"""
from __future__ import annotations

import re
from pathlib import Path

# 30.12.2026: 47 -> 44. Честный ответ получили удаление конкурента
# (/api/miniapp/competitor/{id}), удаление плана прогрева
# (/api/miniapp/warmup/plan/{id}) и отметка плана передачи подарков.
CEILING = 44

_SERVICES = Path(__file__).resolve().parents[1] / "services"
_WRITE = re.compile(
    r'await (?:pool|_db|conn)\.execute\(\s*\n?\s*["\'](?:\s*)(UPDATE|DELETE)',
    re.IGNORECASE)


def _blind() -> list[str]:
    out: list[str] = []
    for path in sorted(_SERVICES.glob("mini_app_*.py")):
        src = path.read_text("utf-8")
        lines = src.split("\n")
        for m in _WRITE.finditer(src):
            ln = src[:m.start()].count("\n") + 1
            chunk = "\n".join(lines[ln - 1:ln + 8])
            if any(w in chunk for w in ("RETURNING", "DELETE 0", "UPDATE 0")):
                continue
            if not re.search(r'return _json_resp\(\{\s*"ok":\s*True', chunk):
                continue
            out.append(f"{path.name}:{ln}")
    return out


def test_слепых_записей_не_становится_больше() -> None:
    bad = _blind()
    assert len(bad) <= CEILING, (
        f"записей, отвечающих «ok» без проверки результата, стало {len(bad)} "
        f"вместо {CEILING}. Добавьте RETURNING и честный 404/503 — либо "
        f"объясните, почему ноль строк здесь законный исход, и поднимите "
        f"потолок осознанно.\n  " + "\n  ".join(bad[-12:]))
    if len(bad) < CEILING:
        raise AssertionError(
            f"стало {len(bad)} — опустите CEILING в этом файле тем же "
            f"коммитом, иначе потолок перестанет сторожить рост")


def test_исправленные_в_этом_коммите_не_вернулись() -> None:
    """Три ручки, которые врали до 30.12.2026, обязаны остаться честными."""
    api = (_SERVICES / "mini_app_api.py").read_text("utf-8")
    assert "DELETE FROM competitors WHERE id=$1 AND owner_id=$2 RETURNING id" in api
    assert '"Конкурент не найден", 404' in api

    warm = (_SERVICES / "mini_app_warmup.py").read_text("utf-8")
    assert "RETURNING id" in warm
    assert '"План прогрева не найден", 404' in warm

    stars = (_SERVICES / "mini_app_stars.py").read_text("utf-8")
    assert '"plan_marked": marked is not None' in stars, (
        "операция уже в очереди: отказать нельзя, промолчать тоже")
