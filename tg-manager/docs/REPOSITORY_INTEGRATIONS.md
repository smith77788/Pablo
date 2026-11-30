# Интеграции открытых репозиториев

Встроенные возможности доступны в существующем приложении Infragram. Версии
источников закреплены, лицензии и изменения перечислены в `third_party/`.

| Источник | Что используется | Где работает |
| --- | --- | --- |
| [instagram-agent-skill](https://github.com/Jakeschincariol/instagram-agent-skill/tree/d03c56bb598be770c60b201f94237e5d1a4268a6) | Проверка подписи, оценка хронометража, относительная статистика, редакторский ответ аудитории | Разделы → Сообщения → Помощник Instagram |
| [Sherlock](https://github.com/sherlock-project/sherlock/tree/c588d7c8b476df9f9c84912a05d1430fb8cdcdae) | 12 прямых шаблонов публичных ссылок по нику | Помощник Instagram → Ссылки по нику |
| [AG-UI](https://github.com/ag-ui-protocol/ag-ui/tree/96caee88f5e441d4901d626b5d199a3e9de7c667) | POST/SSE 1.0, события жизненного цикла и полный снимок результата | Помощник поиска по своей базе контактов |
| [Hallmark](https://github.com/Nutlope/hallmark/tree/04977e15f3dfd6ee4b74c887dac3eb52665d6c92) | Состояния загрузки, ошибки, остановки и повтора; фокус, подписи полей, цели нажатия 44 px | Новые и обновлённые формы Instagram и контактов |
| [Claude-BugHunter](https://github.com/elementalsouls/Claude-BugHunter/tree/1712a82bdc032e9dd27d5d6167b7c95790b172de) | Разделение кандидата, подтверждённого результата и неисправной проверки | Локальный UI-eval и приоритет кода возврата renderer |
| [anthropics/skills](https://github.com/anthropics/skills/tree/e4bb5d960d87126ff3b3a8af1a104b7db67560ba) | Подходы webapp-testing и skill-creator: воспроизводимый запуск и проверяемые утверждения | Матрица размеров, тем и ответов тестового сервера |

## Instagram

Основной модуль аккаунтов, Direct и CRM открывается через «Сообщения» →
«Instagram»; в боте есть одноимённый пункт. Подключение Meta и различия
личного и профессионального аккаунтов описаны в [INSTAGRAM.md](INSTAGRAM.md).
Помощник ниже — отдельные редакторские инструменты внутри того же приложения.

`POST /api/miniapp/instagram/tools` требует действующую авторизацию Infragram.
Действия: `caption`, `reel`, `reply`, `metrics`, `profiles`. Сервис работает
локально с введёнными данными: не подключает Instagram-аккаунты, не отправляет
Direct, не публикует и не изменяет CRM. Поддерживает русский текст и сохраняет
emoji с соединителями Unicode. Сценарный хронометраж и предпросмотр подписи —
приблизительные редакторские оценки.

Статистика сравнивает просмотры с введённой собственной медианой аккаунта.
Отсутствующий знаменатель и ноль не превращаются в выдуманный показатель.
Публичная ссылка по нику не подтверждает существование профиля или его владельца;
связи контактов автоматически не создаются.

## Поиск контактов и AG-UI

`POST /api/miniapp/uch/ai/run` принимает ограниченный `RunAgentInput`: один текст
пользователя, пустые tools/context/state/forwardedProps. Владелец определяется
только серверной авторизацией. События проверены по закреплённой upstream-схеме
`tests/fixtures/ag_ui_1_0_schema.json`.

Движок — существующий поиск по своей базе контактов. Поток сообщает этапы
выполнения и отдаёт готовый ответ. Токеновая генерация не имитируется.
Остановка закрывает соединение; сервер отменяет ожидающую поисковую задачу.
Тайм-аут — 25 секунд; одновременно допускается два поиска владельца на процесс.
Оборванный поток не считается успешным, повтор получает новый runId. Обновление
токена допускает один повтор HTTP 401 до начала потока. Старый `/uch/ai` сохранён.

## Проверки

```bash
python -m pytest tests/test_instagram_tools.py tests/test_instagram_tools_api.py tests/test_contact_agent.py tests/test_repo_port_frontends.py tests/test_miniapp_eval.py -q
node deploy/scripts/test_instagram_tools_dom.mjs
node deploy/scripts/test_contact_agent_dom.mjs
python deploy/scripts/eval_miniapp.py --screen openInstagramTools --width 320 --theme dark --mode empty
```

Браузерные проверки используют Playwright и Chromium через `_chrome.mjs`.
Они не открывают пользовательский профиль и блокируют внешние HTTP(S)-запросы.
Подробности матрицы и интерпретации кандидатов — в [MINIAPP_EVAL.md](MINIAPP_EVAL.md).
