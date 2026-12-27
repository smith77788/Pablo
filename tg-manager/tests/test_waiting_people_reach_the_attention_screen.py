"""Человек, который ждёт ответа дольше суток, попадает в «требует внимания».

Экран сводил упавшие операции, мёртвые прокси и молчащие боты, а самая
дорогая поломка продаж в него не попадала вовсе: покупатель, написавший
вчера и не получивший ответа, нигде не всплывал. Порог тот же, что у метки
на строке «Входящих», и список ждущих отсортирован «дольше всех сверху»,
поэтому первый в ответе и есть старший.
"""
import datetime as dt
from pathlib import Path

from services import mini_app_dashboard

ROOT = Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app" / "screens" / "dashboard.js"


def test_часы_с_момента_времени_честные():
    now = dt.datetime.now(dt.timezone.utc)
    # Нет времени — None, а не ноль: иначе «ждёт 0 ч» читалось бы как «только что».
    assert mini_app_dashboard._hours_since(None) is None
    assert mini_app_dashboard._hours_since("не дата") is None
    hours = mini_app_dashboard._hours_since(now - dt.timedelta(hours=30))
    assert hours is not None and 29.5 < hours < 30.5
    # Наивное время считаем за UTC, а не роняем расчёт.
    naive = (now - dt.timedelta(hours=5)).replace(tzinfo=None)
    assert 4.5 < mini_app_dashboard._hours_since(naive) < 5.5
    # Строка из JSON тоже годится: ящик отдаёт время именно так.
    iso = (now - dt.timedelta(hours=48)).isoformat()
    assert 47.5 < mini_app_dashboard._hours_since(iso) < 48.5


def test_карточка_ждущих_есть_в_экране_и_ведёт_к_отбору():
    src = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
    assert "inbox_waiting" in src, "ждущие должны попадать в «требует внимания»"
    assert "unified_inbox.list_threads" in src, "считаем по тому же единому ящику"
    assert "only_waiting=True" in src
    # Порог — сутки, как у метки на строке «Входящих».
    assert "hours >= 24" in src
    # Нет времени старшего — карточки нет вовсе.
    assert "hours is not None" in src
    assert '"screen": "inbox_waiting"' in src
    body = SCREEN.read_text(encoding="utf-8")
    assert "inbox_waiting:" in body, "кнопка должна вести к отбору ждущих"
    assert "openInboxWaiting" in body
