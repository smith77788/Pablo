"""Хранилище, карточка диалога: ссылка «Открыть в Telegram». Во «Входящих» из
разговора можно сразу прыгнуть к человеку в Telegram, а из карточки диалога в
Хранилище — нет: администратор видел имя и @username текстом, но перейти к чату
приходилось вручную. Теперь, когда у собеседника есть @username, в карточке
есть ссылка https://t.me/<username> (по юзернейму — надёжная диплинк-дверь,
в отличие от tg://user?id, которому нужен access_hash).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VD = (ROOT / "mini_app/screens/vault_dialogs.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", VD)
    assert m, name
    return m.group(0)


def test_dialog_info_links_to_telegram_by_username():
    body = _fn("openVaultDialogInfo")
    assert "Открыть в Telegram" in body
    assert "https://t.me/" in body
    # только при наличии юзернейма, экранированного
    assert "i.peer_username ?" in body
    assert "esc(i.peer_username)" in body
