"""Контрольные суммы файлов миграций — без зависимостей от конфигурации.

Модуль намеренно не импортирует ни `config`, ни `asyncpg`: им пользуются и
тест-храповик, и скрипт `deploy/scripts/lock_migrations.py`, который
запускают в голой среде без переменных окружения продукта.

Зачем контрольные суммы. Раннер миграций ведёт журнал `schema_migrations` и
уже применённый файл второй раз не проигрывает. Поэтому правка старого
`schema_vN.sql` на работающую базу не приедет никогда, а новое окружение
выполнит уже новый текст: схема прода расходится со схемой кода молча.
"""
from __future__ import annotations

import glob
import hashlib
import logging
import os

log = logging.getLogger(__name__)

MANIFEST_NAME = "schema_checksums.txt"
# Корень tg-manager: здесь лежат schema*.sql и манифест, рядом с database/.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def migration_checksum(sql: str) -> str:
    """sha256 текста миграции в том виде, в каком его применяет раннер.

    Раннер читает файл и делает `.strip()` — сумма считается от той же
    строки, чтобы лишний перевод строки в конце файла не выглядел правкой
    миграции.
    """
    return hashlib.sha256(sql.strip().encode("utf-8")).hexdigest()


def parse_checksum_manifest(text: str) -> dict[str, str]:
    """Разобрать `schema_checksums.txt`: {имя файла: sha256}.

    Строка — `<sha256>  <имя файла>`; пустые строки и строки с `#` в начале
    игнорируются, как в манифесте baseline.
    """
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2:
            continue
        digest, name = parts
        out[name] = digest
    return out


def collect_migration_checksums(root: str) -> dict[str, str]:
    """{имя файла: sha256} по всем файлам схемы репозитория.

    Ищет там же, где раннер: в корне `tg-manager` и в `database/`. Дедуп по
    базовому имени — как в `ordered_migration_files`, одно имя применяется
    один раз.
    """
    paths = glob.glob(os.path.join(root, "schema*.sql")) + glob.glob(
        os.path.join(root, "database", "schema*.sql")
    )
    out: dict[str, str] = {}
    for path in sorted(paths):
        name = os.path.basename(path)
        if name in out:
            continue
        with open(path, encoding="utf-8") as f:
            out[name] = migration_checksum(f.read())
    return out


class MigrationManifestMismatch(RuntimeError):
    """Файлы миграций в сборке не совпадают с schema_checksums.txt."""


def manifest_mismatch(root: str = _ROOT) -> dict | None:
    """Сверить файлы схемы сборки с манифестом.

    None — манифеста в сборке нет (сверять не с чем). Иначе
    {"checked": число файлов в манифесте, "changed": [...], "missing": [...],
    "unlocked": [...]}: изменённые после фиксации, удалённые и не вписанные.
    """
    path = os.path.join(root, MANIFEST_NAME)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        locked = parse_checksum_manifest(f.read())
    on_disk = collect_migration_checksums(root)
    return {
        "checked": len(locked),
        "changed": sorted(n for n, d in locked.items() if n in on_disk and on_disk[n] != d),
        "missing": sorted(n for n in locked if n not in on_disk),
        "unlocked": sorted(n for n in on_disk if n not in locked),
    }


def describe_mismatch(report: dict) -> str:
    """Понятный отказ: что не так и что делать, по-русски, без лишнего."""
    parts = []
    for key, label in (("changed", "изменены после фиксации"),
                       ("missing", "удалены"),
                       ("unlocked", "не вписаны в манифест")):
        names = report.get(key) or []
        if names:
            more = f" и ещё {len(names) - 10}" if len(names) > 10 else ""
            parts.append(f"{label}: {', '.join(names[:10])}{more}")
    return (
        "Файлы миграций в этой сборке не совпадают с " + MANIFEST_NAME + " — "
        + "; ".join(parts) + ". Старт остановлен до применения миграций: "
        "работающая база уже применённый файл не переиграет, а новая получит "
        "другую схему. Соберите версию, где тест test_migrations_are_frozen "
        "зелёный (новый файл вписывается командой "
        "python deploy/scripts/lock_migrations.py). Временно пропустить "
        "проверку можно переменной SCHEMA_CHECKSUMS_CHECK=warn."
    )


def check_shipped_migrations(root: str = _ROOT) -> dict | None:
    """Проверка при старте, до подключения к базе и наката миграций.

    Несовпадение — отказ старта (MigrationManifestMismatch) с понятным
    текстом, а не полузапуск на схеме, которая разойдётся с кодом. Такая
    сборка не проходит CI, так что на проде отказ возможен лишь при сборке
    в обход CI; во время старта /health/ready отвечает 503, и платформа
    оставляет прежнюю версию. SCHEMA_CHECKSUMS_CHECK=warn — только запись
    в журнал. Без манифеста в сборке — предупреждение и обычный старт.
    """
    report = manifest_mismatch(root)
    if report is None:
        log.warning("Проверка миграций пропущена: в сборке нет %s", MANIFEST_NAME)
        return None
    if not (report["changed"] or report["missing"] or report["unlocked"]):
        log.info("Файлы миграций совпадают с %s (%d файлов)",
                 MANIFEST_NAME, report["checked"])
        return report
    message = describe_mismatch(report)
    mode = os.getenv("SCHEMA_CHECKSUMS_CHECK", "").strip().lower()
    if mode == "warn":
        log.error("%s (SCHEMA_CHECKSUMS_CHECK=warn: стартую дальше)", message)
        return report
    log.critical("%s", message)
    raise MigrationManifestMismatch(message)
