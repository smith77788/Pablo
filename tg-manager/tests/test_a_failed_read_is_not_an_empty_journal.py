"""Сбой чтения на экране здоровья не выдаётся за «всё хорошо».

НАХОДКА. Экран «Здоровье инфраструктуры» читает три вещи по отдельности:
оповещения детектора, журнал самопочинок и оценку здоровья. Любая из них
при сбое запроса молча превращалась в пустоту — и экран говорил «Оповещений
нет», «История пока пуста», «Оценки пока нет» и даже «Всё в норме» на плитке.
«Ничего не случилось» и «мы не смогли прочитать» выглядели ОДИНАКОВО, а это
ровно то, что запрещает замысел 8: никакой ложности.

Что стережётся здесь:
  * у каждой из трёх частей свой признак сбоя с причиной владельцу;
  * причина берётся у services/owner_reason, а не придумывается на месте;
  * экран на сбое показывает ошибку и повтор, а не пустое состояние;
  * плитка на сбое говорит «состояние неизвестно», а не «всё в норме»;
  * сбой одной части не прячет две другие: они читаются по отдельности.

Замыслы 6, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_api.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "infra.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def infra_health_overview(request")[1] \
              .split("async def infra_health_recover(")[0]


def test_u_kazhdoi_chasti_svoi_priznak_sboya():
    block = _api_block()
    for key in ("alerts_error", "recovery_error", "health_error"):
        assert f'"{key}": {key}' in block, f"экран должен узнать про {key}"
        assert f'{key} = ""' in block, f"{key} по умолчанию пуст"


def test_prichina_beretsya_u_owner_reason():
    block = _api_block()
    assert block.count("_owner_reason.classify(exc).message") == 3
    assert "except Exception as exc:" in block


def test_sboi_odnoi_chasti_ne_pryachet_drugie():
    """Три чтения — три своих try: иначе один сбой гасил бы весь экран."""
    block = _api_block()
    assert block.count("try:") >= 3


def test_ekran_pokazyvaet_oshibku_a_ne_pustotu():
    assert "if (d && d.recovery_error) {" in JS
    assert "Журнал самопочинок не прочитался: " in JS
    assert "if (d && d.alerts_error) {" in JS
    assert "Оповещения не прочитались: " in JS
    assert "if (d && d.health_error) {" in JS
    assert "Оценка здоровья не прочиталась: " in JS


def test_na_sboe_est_povtor():
    i = JS.index("Журнал самопочинок не прочитался")
    assert "'openInfraHealth()'" in JS[i:i + 200], "повтор должен быть рядом"


def test_plitka_ne_obeshchaet_normu():
    i = JS.index("txt('m-ih-val'")
    block = JS[i:].split("\n    // ")[0]
    assert "d.alerts_error" in block
    assert "Состояние неизвестно" in block


def test_prichina_prihodit_slovami_vladeltsu():
    """Признак сбоя не должен оказаться пустой строкой: тогда экран снова
    покажет пустоту. Проверяем на настоящих исключениях, которые и падают
    из этих запросов."""
    import asyncio

    from services import owner_reason

    for exc in (asyncio.TimeoutError(), ConnectionError("нет связи"),
                ValueError("битый json"), RuntimeError("неизвестно что")):
        msg = owner_reason.classify(exc).message
        assert msg.strip(), f"пустая причина для {type(exc).__name__}"
        assert not msg.strip().isascii() or "" == msg, (
            "причина владельцу должна быть по-русски: " + msg)


def test_vse_tri_priznaka_v_otvete_ryadom():
    """Ответ отдаёт все три признака всегда, а не только при сбое: экран не
    должен угадывать, был сбой или ключа просто нет."""
    block = _api_block()
    tail = block.split("return _json_resp({")[-1]
    for key in ("alerts_error", "recovery_error", "health_error"):
        assert key in tail, f"{key} не попал в ответ"
