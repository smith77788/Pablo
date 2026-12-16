# Фактические результаты проверок

Окружение: песочница агента, Python 3.12, зависимости как в CI
(`.github/workflows/tests.yml`), локальный PostgreSQL 16, telethon 1.45.0,
opentele-tg 1.15.3.

| Дата | Набор | Итог |
|---|---|---|
| 16.12.2026 | `tests/test_proxy_scheme_reaches_the_account.py` (29) | все прошли; без исправления `_parse_proxy` — 4 падения |
| 16.12.2026 | `tests/test_proxy_import_detects_protocol_postgres.py` (живой Postgres) | прошёл |
| 16.12.2026 | Все тесты, упоминающие прокси/импорт сессий (без `*_postgres`) | все прошли (1 skip) |
| 16.12.2026 | `tests/*proxy*_postgres.py` | прошли |
| 16.12.2026 | `tests/test_tdata_*.py` (вкл. новый `test_tdata_export_roundtrip.py`, эталон opentele в отдельном процессе) | все прошли; без исправления читателя — 2 падения |
| 16.12.2026 | `tests/test_tdata_export_route_postgres.py` (живой Postgres) | прошёл |
| 16.12.2026 | Храповики + обходчики + тесты `index.html` (560 файлов) | локальный прогон оборван перезапуском окружения; полный набор — CI PR #603 |

Чего локально нет: полного прогона (по правилу владельца его гоняет CI),
запуска настоящего Telegram Desktop, соединения с настоящими DC Telegram.
