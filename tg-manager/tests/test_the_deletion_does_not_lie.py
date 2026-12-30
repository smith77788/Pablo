"""«Удалено» приходит только тогда, когда что-то удалено.

НАХОДКА. Три удаления в мини-аппе отвечали `{"ok": true}` независимо от
того, нашлась ли строка:

* `DELETE /api/miniapp/crm/contact/{id}` — чужой или уже удалённый клиент;
* его же ветка по старому числовому id;
* `DELETE /api/miniapp/template/{id}` — при том, что ВТОРАЯ ручка над ТОЙ ЖЕ
  таблицей (`/api/miniapp/asset_template/{id}`) отвечала честным 404.

Экран на такой ответ показывает «✅ Удалено» и перезагружает список, где
запись стоит на месте: владелец считает, что данные ушли, хотя они целы (или
наоборот — что удалил чужое). Это ровно та ложь, которую запрещает
замысел 8.

Замыслы 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BR = (ROOT / "services" / "mini_app_broadcast.py").read_text("utf-8")
LEGACY = (ROOT / "services" / "contacts_hub" / "legacy_crm.py").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    """Тело функции по имени, с многострочной сигнатурой."""
    i = src.index(f"def {name}(")
    head = src[:i].rsplit("\n", 1)[-1]
    base = len(head) - len(head.lstrip())
    lines = src[i - len(head):].splitlines()
    body: list[str] = []
    started = False
    for ln in lines[0:]:
        if not started:
            body.append(ln)
            if ln.rstrip().endswith(":"):
                started = True
            continue
        if ln.strip() and (len(ln) - len(ln.lstrip())) <= base and not ln.lstrip().startswith(")"):
            break
        body.append(ln)
    return "\n".join(body)


def test_удаление_клиента_по_uuid_проверяет_что_строка_была() -> None:
    body = _fn(BR, "crm_contact_delete")
    assert "RETURNING id, custom_fields->>'legacy_crm_id'" in body
    assert 'return _err("Клиент не найден", 404)' in body


def test_удаление_клиента_по_старому_id_тоже_проверяет() -> None:
    body = _fn(BR, "crm_contact_delete")
    uuid_part, legacy_part = body.split("_uuid.UUID(raw)")[0], body
    assert "RETURNING id" in uuid_part, "ветка старого id тоже обязана проверять"
    assert body.count('404') >= 2, "обе ветки отвечают 404, а не «ok»"


def test_старая_строка_сообщает_была_ли_она() -> None:
    assert "async def forget_legacy_row(pool, owner_id: int, legacy_id: int) -> bool:" in LEGACY
    assert "RETURNING id" in LEGACY
    assert "return row is not None" in LEGACY


def test_две_ручки_над_шаблонами_отвечают_одинаково() -> None:
    first = _fn(BR, "delete_template")
    second = _fn(BR, "asset_template_delete")
    assert '404' in first and '404' in second
    assert "RETURNING id" in first


def test_ни_одно_удаление_в_модуле_не_отвечает_вслепую() -> None:
    """Сторож на весь модуль: DELETE без проверки результата рядом с «ok»."""
    bad: list[str] = []
    for m in re.finditer(r'"DELETE FROM', BR):
        chunk = BR[m.start():m.start() + 700]
        head = BR[:m.start()]
        line = head.count("\n") + 1
        checked = ("RETURNING" in chunk[:300] or "DELETE 0" in chunk
                   or "forget_legacy_row" in chunk[:300])
        if not checked:
            bad.append(f"mini_app_broadcast.py:{line}")
    assert not bad, (
        "удаление отвечает экрану, не узнав, была ли строка: добавьте "
        "RETURNING и 404.\n  " + "\n  ".join(bad))
