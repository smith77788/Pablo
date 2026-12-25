"""`services/error_recovery.py` удалён и не должен вернуться.

Модуль был мёртв с рождения и сам об этом писал в докстринге: «НЕ ПОДКЛЮЧЁН,
дублирует уже работающее». Опаснее всего в нём было не то, что он не работал, а
то, чем он ВЫГЛЯДЕЛ:

  * три действия восстановления — сессия, прокси, зависшая операция — ровно те
    же, что делает ЖИВОЙ `services/recovery_engine.py`
    (`_account_recovery`, `_proxy_recovery`, `_queue_recovery`,
    `_operation_recovery`), подключённый и к боту, и к мини-аппу;
  * класс в нём назывался `RecoveryAction` — слово в слово как в живом движке.
    Агент, подключающий самопочинку к экрану, выбирает по имени и подписи, а не
    по тому, кого уже зовут; в этом продукте так уже уходили данные при слиянии
    контактов;
  * свой контур повторов и свой circuit breaker над ТОЙ ЖЕ очередью операций:
    подключение дало бы двойной retry — то есть второе реальное действие в
    Telegram, а не лишний код.

Его запросы к тому же были написаны по воображаемой схеме (таблица
`operations`, колонки `needs_reauth`, `fail_count`) и однажды уже правились под
настоящую — код выглядел рабочим и выполниться не мог.

Удаление безопасно: модуль не упоминал ни один слой ручек, ни бот, ни main.py.
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_the_module_is_gone():
    assert not (ROOT / "services" / "error_recovery.py").exists()


def test_nothing_imports_it_again():
    bad = []
    for path in [*ROOT.glob("services/*.py"), *ROOT.glob("bot/**/*.py"),
                 ROOT / "main.py"]:
        if not path.exists():
            continue
        src = path.read_text(encoding="utf-8")
        if "error_recovery" in src:
            bad.append(str(path.relative_to(ROOT)))
    assert not bad, f"мёртвый дубль самопочинки снова зовут: {bad}"


def test_the_living_engine_still_does_all_three_recoveries():
    """Удалять можно только то, чьё умение осталось живым."""
    src = (ROOT / "services" / "recovery_engine.py").read_text(encoding="utf-8")
    for name in ("_account_recovery", "_proxy_recovery", "_queue_recovery",
                 "_operation_recovery", "recover_now"):
        assert f"def {name}(" in src or f"async def {name}(" in src, name
    # И он по-прежнему достижим из приложения — источник слоя берём общей
    # дверью, а не путём монолита: ручка переезжает, путь слепнет.
    from tests.miniapp_source import api_source

    assert "recover_now(" in api_source()


def test_the_retry_contour_over_the_queue_is_single():
    """Второй контур повторов над одной очередью — двойное действие в Telegram."""
    worker = (ROOT / "services" / "op_worker.py").read_text(encoding="utf-8")
    assert "_circuit_breaker_state" in worker
    bus = (ROOT / "services" / "operation_bus.py").read_text(encoding="utf-8")
    assert "max_retries" in bus
