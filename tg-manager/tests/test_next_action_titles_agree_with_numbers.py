"""Заголовки подсказок «Что делать дальше» согласуются с числом.

Подсказки писали «Разберите 1 упавших операций», «1 прокси не отвечают»,
«Назначьте прокси 1 аккаунтам»: окончание было выписано один раз, под «много».
Каждый заголовок, где стоит число, берёт слово через plural().
"""
import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[1] / "services" / "next_actions.py"


def test_every_counted_title_uses_plural():
    bad = []
    for line in SRC.read_text(encoding="utf-8").splitlines():
        m = re.search(r'"title":\s*f"(.*)"', line)
        if not m:
            continue
        title = m.group(1)
        if re.search(r"\{(n|_disc|state\['channels'\])\}", title) and "plural(" not in title:
            bad.append(title)
    assert not bad, bad
