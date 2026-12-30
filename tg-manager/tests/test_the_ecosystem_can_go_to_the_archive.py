"""Экосистему можно убрать в архив, а не только стереть насовсем.

На экране экосистем была ровно одна дверь на выход — крестик, который удаляет
сеть вместе со связями безвозвратно. Обратимое «в архив» умел только бот
(`ecosystem_brain.delete_ecosystem` ставит status='archived'). Это замысел 10
docs/INTENT.md: упрощать обращение, а не функциональность, и не удалять там,
где достаточно убрать с глаз.

Второй дефект того же экрана: `status` база отдавала всегда, а список его не
показывал — архивная сеть выглядела как живая.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_networks.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_presence.js").read_text("utf-8")


def _fn(name: str) -> str:
    i = SRC.index(name)
    start = SRC.index("\n", i) + 1
    indent = len(SRC[:i].rsplit("\n", 1)[-1])
    out = []
    for line in SRC[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_ручка_архива_зарегистрирована() -> None:
    assert "/api/miniapp/ecosystem/{eco_id}/archive" in api_routes()


def test_архив_не_удаляет_а_меняет_состояние() -> None:
    body = _fn("async def ecosystem_archive(")
    assert "UPDATE ecosystems SET status=$1" in body
    assert "DELETE FROM ecosystems" not in body


def test_архив_обратим() -> None:
    body = _fn("async def ecosystem_archive(")
    assert 'want = "archived" if archived else "active"' in body
    assert 'body.get("archived", True)' in body


def test_чужую_экосистему_не_тронуть() -> None:
    body = _fn("async def ecosystem_archive(")
    assert "owner_id=$3" in body
    assert "Экосистема не найдена" in body
    assert "404" in body


def test_состояние_перечитывается_из_базы() -> None:
    body = _fn("async def ecosystem_archive(")
    assert "SELECT status FROM ecosystems WHERE id=$1 AND owner_id=$2" in body
    assert "База не подтвердила новое состояние экосистемы" in body
    assert "503" in body


def test_действие_попадает_в_историю() -> None:
    body = _fn("async def ecosystem_archive(")
    assert "record_manual_action" in body
    assert "require_audit=True" in body
    assert '"ecosystem_archive" if archived else "ecosystem_restore"' in body


def test_без_владельца_ручка_молчит() -> None:
    assert "Unauthorized" in _fn("async def ecosystem_archive(")


def test_кнопка_архива_есть_в_строке_экосистемы() -> None:
    assert "${ecoArchBtn(r)}" in JS
    body = _js_fn("function ecoArchBtn(")
    assert "ecoArchSet(" in body
    assert "Вернуть из архива" in body


def test_архивная_сеть_помечена_в_списке() -> None:
    assert "в архиве" in JS
    assert "function ecoArch(r)" in JS
    assert "'archived'" in _js_fn("function ecoArch(")


def test_архивация_спрашивает_подтверждение_и_объясняет_обратимость() -> None:
    body = _js_fn("async function ecoArchSet(")
    assert "askConfirm(" in body
    assert "это не удаление" in body


def test_возврат_из_архива_не_спрашивает_лишнего() -> None:
    """Вернуть сеть — безобидно: подтверждение только на уход в архив."""
    body = _js_fn("async function ecoArchSet(")
    assert "if (archived && !await askConfirm(" in body


def test_экран_обновляет_состояние_ответом_базы() -> None:
    body = _js_fn("async function ecoArchSet(")
    assert "r.status" in body
    assert "openEcosystemsRender()" in body
