"""Удаление аккаунта говорит, что остановится вместе с ним.

РАЗРЫВ. Удаление стирало строку `tg_accounts` и считалось сделанным. Но на
аккаунт ссылаются живые вещи БЕЗ внешнего ключа: перехваты слов, ИИ-менеджеры,
планы прогрева. После удаления они оставались «активными», указывая на аккаунт,
которого нет: перехват ничего не ловил, менеджер не мог ответить, и ни одно
место об этом не говорило. Владелец видел зелёный статус и ждал лидов.
Замыслы 2, 7, 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from services import account_teardown as td

ROOT = Path(__file__).resolve().parents[1]
ACC = (ROOT / "services" / "mini_app_accounts.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")


@pytest.mark.parametrize("n,word", [(1, "перехват слов"), (2, "перехвата слов"),
                                    (5, "перехватов слов"), (21, "перехват слов"),
                                    (11, "перехватов слов")])
def test_the_consequences_are_counted_in_russian(n: int, word: str) -> None:
    assert td.lines({"keyword_watchers": n}) == [f"⏹ Остановится {n} {word}"]


def test_a_zero_is_not_a_line() -> None:
    assert td.lines({"keyword_watchers": 0, "persona_profiles": 0}) == []
    assert td.lines({}) == []


def test_history_is_named_as_history_not_as_a_loss() -> None:
    out = td.lines({"inbox_messages": 12, "account_warmup_plans": 1})
    assert out == ["⏹ Остановится 1 план прогрева",
                   "📚 Останется историей: 12 сообщений во «Входящих»"], out


def test_the_teardown_only_touches_the_owners_rows() -> None:
    src = (ROOT / "services" / "account_teardown.py").read_text(encoding="utf-8")
    body = src[src.index("async def teardown"):]
    assert body.count("WHERE owner_id=$1 AND account_id=$2") == 4, (
        "уборка обязана оставаться в пределах одного владельца и аккаунта")
    assert td.REASON in src and "status='paused'" in body
    # Останавливаем только то, что ещё работает: иначе отчёт считал бы заново
    # уже остановленное и врал бы владельцу.
    assert "AND status <> 'paused'" in body and "AND is_active" in body


def test_the_preview_changes_nothing() -> None:
    src = (ROOT / "services" / "account_teardown.py").read_text(encoding="utf-8")
    body = src[src.index("async def preview"):src.index("async def teardown")]
    for word in ("UPDATE", "DELETE", "INSERT"):
        assert word not in body, "предпросмотр обязан быть читающим"
    assert "SELECT COUNT(*)" in body


def test_the_delete_and_the_teardown_are_one_transaction() -> None:
    body = ACC[ACC.index("async def account_delete(request"):ACC.index("async def _export_tdata")]
    assert "conn.transaction()" in body
    assert "_td.teardown(conn, uid, acc_id)" in body
    assert '"stopped": stopped' in body and '"lines": _td.lines(stopped)' in body


def test_the_preview_route_exists_and_checks_the_owner() -> None:
    assert 'add_get("/api/miniapp/account/{acc_id}/delete_preview",' in ACC
    body = ACC[ACC.index("async def account_delete_preview"):ACC.index("async def account_delete(request")]
    assert "SELECT phone FROM tg_accounts WHERE id=$1 AND owner_id=$2" in body
    assert '_err("Аккаунт не найден", 404)' in body


def test_the_screen_asks_with_the_consequences() -> None:
    body = JS[JS.index("async function deleteAccount"):JS.index("// ── Re-authorization")]
    assert "/delete_preview'" in body
    assert "ls.join('\\n')" in body
    # Нечитаемые последствия — это сказанная вслух неизвестность, а не тишина.
    assert "Не удалось проверить, что ещё держится" in body
    # После удаления владелец видит, что именно остановилось.
    assert "askConfirm('Аккаунт удалён.\\n\\n' + done.join('\\n'))" in body
