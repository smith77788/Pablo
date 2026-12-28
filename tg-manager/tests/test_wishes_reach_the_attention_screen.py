"""«Просят то, чего нет» видно в «Итогах», а не только в карточке клиента.

Желание клиента («есть размер M?», «когда будет чёрный?») — это деньги,
которые уже пришли и ушли ни с чем. Реестр желаний (crm_wishes) живёт внутри
карточки клиента: владелец не видит ни что просят чаще всего, ни скольким
людям он обещал сообщить.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text(encoding="utf-8")


def test_карточка_желаний_есть_и_считает_тем_же_реестром():
    assert '"wishes_waiting", "medium"' in SRC
    # Счёт и группы берутся из реестра желаний, а не пишутся заново.
    assert "from services.crm_promises import count_wish_waiting, wish_groups" in SRC
    assert "count_wish_waiting(pool, uid)" in SRC and "wish_groups(pool, uid" in SRC
    assert re.search(r"_blk14[,)]", SRC), "блок не включён в сбор карточек"
    # Карточка — про деньги, а не про технику.
    money = re.search(r"const money = new Set\((.*?)\);", SCREEN, re.S)
    assert money and "wishes_waiting" in money.group(1)


def test_карточка_не_обещает_того_чего_система_не_делает():
    # «Ждут» — это те, кто САМ просил сообщить (флаг notify у реестра).
    assert "сами просили сообщить" in SRC
    # Сообщение клиенту не уходит само — об этом сказано прямо.
    assert "сообщение им не уходит само" in SRC
    # Просили, но сообщить не просили — догонять их нечем, и это сказано.
    assert "догонять их нечем" in SRC
