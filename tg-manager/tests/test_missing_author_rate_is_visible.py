"""Продажи по авторским ссылкам идут, а ставка не задана — об этом сказано.

Без ставки выплаты не считаются вовсе: ни в приложении, ни в боте. Владелец
при этом видел отчёт по авторам без единой суммы к выплате и не понимал,
почему. Саму ставку продукт не выдумывает — это решение владельца о
деньгах, и карточка только говорит, чего не хватает.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "services" / "mini_app_dashboard.py"
SCREEN = ROOT / "mini_app" / "screens" / "dashboard.js"


def test_карточка_про_незаданную_ставку_не_придумывает_ставку():
    src = SRC.read_text(encoding="utf-8")
    block = src.split("_blk12", 1)[1].split("def _collector", 1)[0]
    assert "author_rate_unset" in block
    assert "rate_of" in block and "rate is None" in block
    # Ставку назначает владелец: ни числа, ни процента в карточке нет.
    assert "set_rate" not in block, "ставку здесь не задаём"
    assert "%" not in block.split("add(", 1)[1].split(")", 1)[0]
    # Карточка появляется, только если продажи по ссылкам действительно есть.
    assert 'int(a.get("orders") or 0) > 0' in block


def test_карточка_ведёт_к_отчёту_по_авторам():
    src = SRC.read_text(encoding="utf-8")
    assert '"screen": "growth"' in src
    body = SCREEN.read_text(encoding="utf-8")
    assert "growth: () =>" in body and "openSalesGrowth" in body
    # Денежная карточка должна попасть в денежную группу, а не в технику.
    assert "'author_rate_unset'" in body
