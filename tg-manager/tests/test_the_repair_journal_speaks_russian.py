"""Журнал самопочинок говорит словами и называет, ЧТО чинили.

НАХОДКА. На экране «Здоровье инфраструктуры» журнал показывал вид и
действие кодом («операция · resume»), а про что именно запись — не показывал
вовсе, хотя бот имя из подробностей печатает.

Что стережётся здесь:
  * слова даёт сервер, один источник на бота и мини-апп;
  * подробности движка читаются ради имени и наружу НЕ уходят;
  * экран предпочитает слова сервера, старый словарь — только запасной;
  * имя из подробностей экранируется: его пишут не мы.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_api.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "infra.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def infra_health_overview(request")[1] \
              .split("async def infra_health_recover(")[0]


def test_slova_beret_u_dvizhka_a_ne_pishet_svoi():
    block = _api_block()
    assert "_rec_words.type_ru(" in block
    assert "_rec_words.action_ru(" in block
    assert "_rec_words.about(" in block


def test_podrobnosti_ne_uhodyat_naruzhu():
    block = _api_block()
    assert "completed_at, details " in block, "имя берётся из подробностей"
    assert "target_type, target_id, trigger" in block, (
        "без target_id в выборке номер записи взять неоткуда")
    assert 'd.pop("details", None)' in block, "а наружу они не идут"


def test_ekran_predpochitaet_slova_servera():
    i = JS.index("txt('ihRecovery', recovery.map")
    block = JS[i:i + 1200]
    assert "r.type_ru || ihRecoveryRu(" in block
    assert "r.action_ru || ihActionRu(" in block


def test_imya_ekraniruetsya_i_pustoe_ne_risuetsya():
    i = JS.index("txt('ihRecovery', recovery.map")
    block = JS[i:i + 1200]
    assert "r.about ? `<div class=\"row-val\">${esc(r.about)}</div>` : ''" in block


def test_pro_chto_zapis_imya_ili_nomer():
    from services import recovery_engine as rec
    assert rec.about({"details": {"label": "Аккаунт Синтетик"}}) == "Аккаунт Синтетик"
    assert rec.about({"details": '{"op_type": "broadcast"}'}) == "broadcast"
    assert rec.about({"details": None, "target_id": 42}) == "№42"
    assert rec.about({"details": "не json", "target_id": None}) == ""
