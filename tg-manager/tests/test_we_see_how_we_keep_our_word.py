"""Экран обещаний показывает, как владелец держит слово.

Список говорил, что горит сейчас, но не говорил главного: держит ли
владелец слово вообще. «31 из 40 в срок за 30 дней» — это та мера, ради
которой реестр обещаний и нужен (docs/INTENT.md, пункты 6 и 11).

Мера честна ровно настолько, насколько честны отметки: «Сделано» ставит
человек, и экран об этом прямо говорит — иначе число выдавало бы себя за
доставку.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")


def test_считаются_только_наши_обещания_со_сроком():
    i = API.index("COUNT(*) FILTER (WHERE updated_at <= due_at) AS in_time")
    sql = API[i:i + 700]
    assert "who = 'us'" in sql, "за клиентские обещания владелец не отвечает"
    assert "status = 'done'" in sql
    assert "due_at IS NOT NULL" in sql, "без срока «в срок» не бывает"
    assert "owner_id = $1" in sql
    assert "updated_at > NOW() - INTERVAL" in sql, "окно то же, что у списка"
    # Считает база по всем строкам, а не экран по видимым пятидесяти.
    assert '"kept_in_time": int(kept["in_time"]) if kept else 0' in API
    assert '"kept_late": int(kept["late"]) if kept else 0' in API
    # Своя пятисотка не молчит.
    assert 'log.exception("promises_list kept uid=%s", uid)' in API


def test_экран_не_выдаёт_отметки_за_доставку():
    i = SCREEN.index("🤞 Держим слово")
    body = SCREEN[i - 300:i + 600]
    assert "Считаем по вашим отметкам «Сделано»." in body
    assert "' в срок'" in body and "с опозданием" in body
    # Нечего считать — строки нет вовсе, а не «0 из 0».
    assert "const kept = Number(d.kept_in_time) + Number(d.kept_late);" in SCREEN
    assert "? '<div style=\"margin:0 16px 8px" in body
    assert "chips + word + head" in SCREEN
