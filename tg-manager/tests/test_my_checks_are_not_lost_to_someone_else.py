"""«Мои проверки» не пропадают, когда тот же объект проверил кто-то ещё.

`reg_check_cache` — ОБЩИЙ кэш с ключом (entity_id, entity_type), и колонку
`checked_by` при каждой проверке перезаписывает последний проверявший. История
«мои проверки» и кнопка «Наблюдать» читали именно её, поэтому:

  * объект, проверенный после владельца кем-то другим, молча исчезал из его
    истории — и чем популярнее объект, тем вернее он исчезал;
  * кнопка «Наблюдать» отвечала «Сначала проверьте этот объект» ровно тому,
    кто его проверял.

Кэш остался общим (результат проверки один на всех и переиспользуется), а
«кто что смотрел» переехало в свой журнал `reg_check_views` — одна строка на
владельца и объект (schema_v428).
"""
import pathlib
import re

from tests.miniapp_source import py_function

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _migration() -> str:
    return (ROOT / "schema_v577_reg_check_views.sql").read_text(encoding="utf-8")


def test_the_personal_journal_exists_and_is_one_row_per_owner_and_object():
    sql = _migration()
    assert "CREATE TABLE IF NOT EXISTS reg_check_views" in sql
    assert re.search(r"PRIMARY KEY\s*\(\s*owner_id,\s*entity_id,\s*entity_type\s*\)", sql)


def test_the_migration_keeps_what_the_shared_cache_still_remembers():
    """История не обнуляется переездом: что уцелело в кэше — переносим."""
    sql = _migration()
    assert "INSERT INTO reg_check_views" in sql
    assert "FROM reg_check_cache" in sql
    assert "checked_by IS NOT NULL" in sql
    assert "DO NOTHING" in sql


def test_the_migration_is_locked():
    locked = (ROOT / "schema_checksums.txt").read_text(encoding="utf-8")
    assert "schema_v577_reg_check_views.sql" in locked


def test_a_check_writes_the_owners_own_row():
    fn = py_function("services/registration_checker.py", "cache_result")
    assert "INSERT INTO reg_check_views" in fn
    assert "DO UPDATE SET checked_at = now()" in fn
    # Запись журнала не может стоить результата проверки: она отдельная и
    # fail-soft, как и запись самого кэша.
    assert fn.count("except Exception") >= 2


def test_my_checks_are_read_from_my_own_journal():
    fn = py_function("services/mini_app_api.py", "reg_check_history")
    assert "reg_check_views" in fn
    assert "v.owner_id=$1" in fn
    assert "checked_by=$1" not in fn, "общая колонка снова решает, чья это проверка"
    # Итог считается по тому же журналу, иначе число и список разойдутся.
    assert "COUNT(*) FROM reg_check_views WHERE owner_id=$1" in fn


def test_the_follow_button_trusts_my_own_journal():
    # Дверь наблюдения живёт одна — в services/mini_app_entity_follows.py:
    # две ветки продукта завели её одновременно, и два набора маршрутов на
    # один путь были бы «последний побеждает».
    # Поиск объекта вынесен в _known_entity: им же пользуется команда /follow.
    assert "start_follow" in py_function("services/mini_app_entity_follows.py", "follow_add")
    fn = py_function("services/mini_app_entity_follows.py", "_known_entity")
    assert "FROM reg_check_views" in fn
    assert "v.owner_id=$1 AND v.entity_id=$2" in fn
    assert "reg_check_cache" not in fn
