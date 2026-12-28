"""Сделка без движения видна на самой доске, а не только в «Итогах».

«Итоги» давно говорят «Сделки без движения: 5», а на доске эти пять выглядели
как живые: владелец шёл по подсказке и не понимал, какие именно забыты. Порог
при этом обязан быть ОДИН: своё число на доске и своё в «Итогах» — это
подсказка, которая никуда не ведёт.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.mini_app_deals_board import STALE_DAYS, deal_payload, stale_days

ROOT = Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app" / "screens" / "deals_board.js"


def _row(days_ago, stage="lead"):
    at = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return {"id": 1, "stage": stage, "title": "Сделка", "contact": "", "value": 0,
            "currency": "RUB", "notes": "", "updated_at": at}


def test_без_движения_считается_в_полных_днях_и_только_за_порогом():
    now = datetime.now(timezone.utc)
    assert stale_days(now - timedelta(days=20), now) == 20
    # День до порога — ещё не «забыта»: две недели назначены не для красоты.
    assert stale_days(now - timedelta(days=STALE_DAYS - 1), now) is None
    assert stale_days(now - timedelta(days=STALE_DAYS, hours=1), now) == STALE_DAYS
    # Времени правки нет вовсе — доска не вправе называть сделку забытой.
    assert stale_days(None, now) is None
    # Наивное время считаем UTC, как и везде в продукте.
    assert stale_days((now - timedelta(days=30)).replace(tzinfo=None), now) == 30


def test_выигранную_и_проигранную_забытой_не_зовут():
    assert deal_payload(_row(40), "RUB")["stale"] == 40
    for stage in ("won", "lost"):
        assert deal_payload(_row(40, stage), "RUB")["stale"] is None, stage


def test_порог_один_у_доски_и_у_итогов():
    dash = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
    assert "from services.mini_app_deals_board import STALE_DAYS as _STALE" in dash
    assert "INTERVAL '{_STALE} days'" in dash, "в «Итогах» порог не прибит числом"


def test_карточка_доски_говорит_сколько_дней_без_движения():
    body = SCREEN.read_text(encoding="utf-8")
    assert "Number(d.stale) > 0" in body, "рисуем только когда сервер посчитал"
    assert "дн. без движения" in body


def test_на_доске_есть_отбор_только_забытых():
    body = SCREEN.read_text(encoding="utf-8")
    assert "dkToggleStale()" in body and "_DK_STALE" in body
    # Чипа нет, пока забытых нет: кнопка, отбирающая ноль, сломана на вид.
    assert "_dkStaleTotal() || _DK_STALE" in body
    # Под отбором карточка контакта не выдаётся за свежую — её просто нет.
    assert "if (_DK_STALE && !(Number(c.stale) > 0)) return false;" in body
    # Отбор ЧИТАЮЩИЙ: он уходит на сервер, а не режет загруженные карточки.
    assert "'/api/miniapp/crm/board?stale=' + (_DK_STALE ? '1' : '0')" in body
    assert "return loadDealsBoard();" in body
    # И доска говорит, что под отбором в ней лежит.
    assert "Показаны сделки без движения, самые старые сверху" in body
    assert "Карточки воронки под этим отбором не показываются" in body


def test_забытые_считает_база_а_не_загруженная_страница():
    """Счёт забытых — по ВСЕЙ базе, иначе «трое» значит «трое среди первой
    страницы колонки», и число меняется от нажатия «Показать ещё»."""
    src = (ROOT / "services" / "mini_app_deals_board.py").read_text(encoding="utf-8")
    assert "COUNT(*) FILTER (" in src, "счёт делает база"
    assert "d.stage NOT IN ('won', 'lost')" in src
    assert "INTERVAL '{STALE_DAYS} days'" in src, "порог общий, а не прибит числом"
    assert '"stale_count": int(d.get("stale_count") or 0),' in src
    assert '"stale_total"' in src
    body = SCREEN.read_text(encoding="utf-8")
    # Экран берёт готовый серверный счёт, а не пересчитывает по карточкам.
    assert "Number((_DK || {}).stale_total || 0)" in body
    assert "Number(col.stale_count) > 0" in body
