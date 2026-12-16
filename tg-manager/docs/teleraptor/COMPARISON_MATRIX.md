# Сравнительная матрица TeleRaptor ↔ Infragram

Источник по TeleRaptor — только публичная документация `docs.teleraptor.ru`
(индекс `llms.txt`, страницы модулей; снято 16.12.2026). Закрытый код не
изучался и не копировался. Состояние Infragram — по коду ветки
`claude/project-thread-mqm85n` (база `dbbc2e7`), с указанием файла.

Статусы: **verified** — есть и проверено тестом в этом цикле; **present** —
есть в коде, в этом цикле поведенчески не перепроверялось; **fixed** — был
дефект, исправлен и проверен; **new** — не было, реализовано и проверено;
**excluded** — сознательно не делается (причина указана); **blocked**.

| Модуль TeleRaptor | Что умеет (по докам) | Infragram | Статус | Доказательство |
|---|---|---|---|---|
| Прокси: форматы | `IP:port:login:pass`, `login:pass@IP:port` | Принимались только строки со схемой; теперь оба формата + `host:port@login:pass`, `host:port`, `socks5h`/`socks4a` | **new** | `services/proxy_format.py`; `tests/test_proxy_scheme_reaches_the_account.py` |
| Прокси: типы | SOCKS, HTTP, MTProto | SOCKS5/SOCKS4/HTTP принимались, но транспорт аккаунта всегда подключал SOCKS5 → HTTP/SOCKS4 не работали | **fixed** | `account_manager._parse_proxy`; тот же тест (настоящие локальные прокси) |
| Прокси: MTProto | Поддерживается | Не было; теперь ссылки `tg://proxy`, `t.me/proxy`, `mtproto://`, секреты 16 байт и `dd`, аккаунт подключается MTProxy-транспортом Telethon, живость проверяется настоящим MTProto-обменом, секрет маскируется в логах. Секреты `ee` (fake-TLS) Telethon не умеет — отказ с объяснением | **new** | `services/proxy_format.py`, `services/mtproxy_probe.py`; `tests/test_mtproxy_support.py` (настоящий Telethon против локального MTProxy: проверены тег протокола и DC) |
| Прокси: проверка определяет протокол | «Определяет HTTP/SOCKS и записывает в список» | При импорте без схемы — рукопожатие до DC; «Проверить» исправляет неверный тип | **new** | `services/proxy_autodetect.py`; `tests/test_proxy_import_detects_protocol_postgres.py` |
| Импорт `.session` + `.json` | «Обычно файлы session идут в паре с файлами json»; без json «аккаунт может получить бан» (`general/accounts`, `misc/wtf-is-telegram-session`) | `.json` игнорировался; Pyrogram `.session` отклонялся, хотя экран обещал «Telethon/Pyrogram». Теперь устройство, языки и 2FA из `.json` идут в проверочное подключение и в аккаунт, приложение — если оно есть в пуле `TG_API_POOL`; Pyrogram читается; ZIP пар импортируется пачкой | **fixed / new** | `services/session_files.py`, `account_manager.import_from_session_file` / `import_session_pairs_from_zip`; `tests/test_session_json_pairs.py` (4 падения без исправления), `tests/test_session_pairs_route_postgres.py` |
| Конвертер tdata → session | Есть | Был, но нативный разбор не читал настоящие файлы (держался на opentele) | **fixed** | `services/tdata_converter.py`; `tests/test_tdata_export_roundtrip.py` |
| Конвертер session → tdata | Есть | Не было | **new** | `services/tdata_writer.py`, кнопка «🗂 Скачать tdata»; `tests/test_tdata_export_route_postgres.py`, эталон opentele |
| Менеджер аккаунтов: роли, параметры подключения, 2FA в файле | Роли, правка параметров из JSON, запись известного 2FA (`izmenenie-roli`, `changing-accounts-params`) | Роли (теги), перегенерация устройства, запись известного пароля 2FA | present | `account_bulk_attrs.add_role/regenerate_versions`, дверь записи 2FA |
| Менеджер аккаунтов: поиск, папки, метки | Есть | Есть (фильтры, кластеры, метки, папки чатов) | present | `services/mini_app_accounts.py`, `schema_v314_fleet_tags_views.sql` |
| 2FA: смена/снятие | Есть | Есть | present | `profile_setter_engine.set_2fa_password` / `reset_2fa` |
| Закрыть чужие сеансы | Есть | Есть (все или выбранный) | present | `profile_setter_engine.close_other_sessions`, `ResetAuthorizationRequest` |
| Приватность | Есть | Есть (номер, приглашения, «был в сети») | present | `profile_setter_engine.set_privacy` |
| Экспорт данных аккаунтов | «Информация о выделенных аккаунтах будет выгружена в Excel-файл» (`vygruzka-informacii-ob-akkauntakh`) | Кнопка «📤 Выгрузить список» отдавала JSON с английскими ключами. Теперь Excel: русские колонки, та же метка состояния, что на экране, прокси без логина и пароля, роли, 2FA (только признак), устройство; под кодом Infragram и с сигналом владельцу; формулы из имён Telegram пишутся текстом. Строка сессии и tdata — под кодом Infragram, как раньше | **fixed / new** | `services/account_export_xlsx.py`, `GET /api/miniapp/accounts/export_xlsx`; `tests/test_accounts_export_xlsx_postgres.py` |
| Чекер аккаунтов (жив/спамблок) | Есть | Быстрая и полная (через @SpamBot) проверка | present | `mini_app_accounts` (`accounts/check`) |
| Апелляции к @SpamBot (заморозка) | Есть | Есть, с журналом | present | `account_manager.appeal_spamblock`, `account_rehab.run_manual_appeal` |
| Профили: имя, био, аватар, истории | Есть | Есть + spintax + истории | present | `profile_setter_engine`, `story_manager` |
| Автоответчик | Есть | Есть (боты/воркфлоу) | present | `services/auto_responder.py` |
| Создатель чатов и каналов | Есть | Есть (фабрики, Community Builder) | present | `operation_bus` (create_channel и др.) |
| Парсер аудитории | Есть | Есть | present | `parsed_audiences`, `services/parser.py` |
| Инвайтер | Есть | Есть, с канарейкой/дедупом | present | `services/invite_engine.py` |
| Spintax, списки и метки, работа по ID | Есть | Есть | present | `spintax_service`, теги, `audience_filters` |
| Репортер | Есть | Trust & Safety: дела, подтверждение, официальные причины | present | `abuse_report.py`, `report_draft.py` |
| Спамер в ЛС, упоминания в историях | Массовые ЛС незнакомым, отметки в историях | ЛС-кампании есть; расширять в сторону массовой рассылки незнакомым не будем | **excluded** | рамки проекта: без инструментов массового спама |
| Bulk Actions «накрутка» (подписчики, реакции, голоса, кнопки, рефералы) | Искусственная активность | Не расширяется | **excluded** | накрутка — обман площадки и людей |
| Регистратор аккаунтов, чекер номеров, «Golden Farm», монетизация | Массовая регистрация, перебор номеров | Не делается | **excluded** | нарушает правила Telegram / приватность |
| Teleraptor Web (вход в web-клиент в один клик) | Перенос авторизации в браузер | Нет | **excluded (пока)** | перенос ключа в браузер = второй адрес той же сессии; выгрузка tdata закрывает задачу «открыть аккаунт руками» |
| Клонер чатов | Копирование чужого чата | Есть клонирование с адаптацией своего контента | present (частично) | `clone_adapt_engine.py`; копирование чужого контента не расширяется (права на контент) |

## Где Infragram сильнее (по коду)

- Операции как сущность: очередь, аренда аккаунтов, пауза/отмена из базы,
  восстановление после деплоя, идемпотентность необратимых шагов.
- Единый пульс здоровья аккаунтов, карантин, Ban Weather.
- Шифрование сессий и прокси в базе, код Infragram на опасных действиях,
  журнал каждой выдачи ключа.
- Мини-апп и бот (Telegram-native), мультиаккаунт владельцев.
- После этого цикла: протокол прокси исправляется сам; выгрузка tdata ставит
  аккаунт на паузу против AUTH_KEY_DUPLICATED; нативный импорт tdata читает
  папки с несколькими аккаунтами, на которых эталонный opentele уходит в
  рекурсию.
