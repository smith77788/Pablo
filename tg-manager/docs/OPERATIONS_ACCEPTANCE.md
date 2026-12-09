# Операционная приёмка Infragram

Сравнение с конкурентами засчитывается только на одинаковом сценарии и при
известных условиях теста. Публичный список функций не подтверждает скорость,
надёжность или стоимость эксплуатации.

## Первый контроль: HTTP readiness не усугубляет отказ базы

На одном экземпляре приложения одновременные HTTP-проверки `/health/ready`
делят один запрос к базе. Его результат переиспользуется 500 мс после
завершения; затем следующий запрос запускает свежую проверку. Это внутреннее
окно, а не кеш для прокси: ответ по-прежнему отдаётся с
`Cache-Control: no-store`. Отмена отдельного HTTP-запроса не прерывает
общую проверку; завершение приложения отменяет её. Отдельный heartbeat
сохраняет прямую проверку готовности. `/health` не зависит от базы.

Локальный прогон через боевую регистрацию HTTP-маршрутов и подставной пул:

| 100 одновременных HTTP-запросов | На c7d598f | После правки | Коды после правки |
| --- | ---: | ---: | --- |
| База отвечает | 100 запросов / пик 100 | 1 запрос / пик 1 | 100 × 200 |
| База отказывает | 100 запросов / пик 100 | 1 запрос / пик 1 | 100 × 503 |
| База не отвечает до таймаута | 100 запросов / пик 100 | 1 запрос / пик 1 | 100 × 503 |

```bash
cd tg-manager
python -m pytest --noconftest -o asyncio_mode=auto -o addopts= -q tests/test_readiness_probe.py
```

Это измерение количества вызовов пула, не измерение пропускной способности
PostgreSQL или времени восстановления на Railway. Сбой или восстановление,
произошедшие сразу после замера, попадут в следующее окно проверки, а не в
оставшиеся 500 мс предыдущего окна.

## Проверка перезапуска реального PostgreSQL

Временный PostgreSQL 16.16, HTTP на loopback, пул из двух подключений.
Тест создаёт свой кластер и собственную запись. Три прогона: после
завершения остановки PostgreSQL первый HTTP 503 получен за 0,407–0,409 с.
После завершения запуска PostgreSQL первый HTTP 200 получен за 0,425–0,431 с.
Во время отказа `/health` оставался 200; после рестарта проверочная запись
сохранилась. Интервалы не включают время запуска или остановки БД.

Для повторения укажите каталог бинарников локального PostgreSQL и запускайте
от непривилегированного пользователя. Тест не использует DSN, рабочую БД
или Telegram:

```bash
cd tg-manager
INFRAGRAM_READINESS_PG_BIN=/usr/lib/postgresql/16/bin python -m pytest \
  --noconftest -o asyncio_mode=auto -o addopts= -qs \
  tests/test_readiness_probe.py -k real_postgres
```

## Рабочие пространства: запись целиком, чтение после отказа

Создание из Mini App использует тот же транзакционный путь, что и бот.
Интеграционный HTTP-тест с PostgreSQL прерывает добавление владельца
ограничением тестовой таблицы: до исправления оставалось пространство без
владельца, после исправления нет обеих записей. После снятия ограничения
Mini App создаёт одно пространство с одним владельцем. Поддерживаемые длины
названия и описания сохраняются.

При остановленной базе список и карточка отвечают 503 с подсказкой повторить
чтение; после запуска снова отдают то же пространство и роль. Чужая карточка
не открывается до и после отказа. Тест изолирует запросы от платформенного
слоя авторизации; не является проверкой боевого Telegram или Railway.

Для мобильного интерфейса отдельно используется HTTP-имитация сбоя:

```bash
cd tg-manager
node deploy/scripts/check_workspace_recovery.mjs
```

## Холодный старт и возврат предыдущей версии

На старой версии обновление меню Telegram выполнялось до запуска HTTP.
Теперь меню обновляется отдельной задачей с пределом ожидания 15 секунд:
готовность Mini App от этого вызова не зависит.

Один локальный прогон, настоящий процесс `main.py`, PostgreSQL 16.16,
роль `web`, искусственная задержка обновления меню 8 секунд. Для холодных
прогонов у каждой версии была своя пустая БД. Прогоны на уже подготовленной
БД использовали один и тот же стенд. Отсчёт от запуска процесса до первого
HTTP 200 на `/health/ready`:

| Этап | Готовность | Меню завершилось к моменту проверки |
| --- | ---: | --- |
| ca1b796, пустая БД | 16,117 с | Да |
| Новая версия, пустая БД | 5,458 с | Нет |
| Новая версия, подготовленная БД | 3,727 с | Нет |
| Возврат на ca1b796, та же подготовленная БД | 11,399 с | Да |

Стенд также проверил ответ Mini App, отказ неавторизованного доступа и
сохранность тестовой записи после смены версий. Это не замер переключения
трафика Railway, не проверка совместимости произвольных миграций и не
гарантия восстановления боевого сервиса за указанное время.

```bash
cd tg-manager
python deploy/scripts/check_release_transition.py \
  --pg-bin /usr/lib/postgresql/16/bin \
  --previous /path/to/previous-checkout/tg-manager
```

## CRM: открытие карточки клиента под нагрузкой

Карточка в CRM запрашивает только 10 полей, которые показывает или редактирует.
Обычный профиль контакта и его история остаются неизменными. Проверено с
подписанными тестовыми сеансами: чужая карточка не открывается, без сеанса
запрос отклоняется. Проверены данные и заметки в ответе, а не только HTTP-код.

Локальный PostgreSQL 16.16, 5 000 синтетических контактов, до 24 одновременных
HTTP-запросов, 6 подключений к БД. По 144 запроса в каждом из трёх прогонов;
в таблице медианы показателей прогонов. Для замеров старой карточки у
выбранных тестовых контактов есть 50 записей истории.

| Сценарий | p50 | p95 | Размер тела ответа | SQL на запрос |
| --- | ---: | ---: | ---: | ---: |
| Карточка через общий профиль | 37,34 мс | 63,37 мс | 68 327 байт | 4 |
| Карточка CRM с компактным ответом | 9,34 мс | 13,44 мс | 290 байт | 1 |
| Список CRM, без правки | 63,30 мс | 112,04 мс | 15 143 байт | 3 |

Оптимизацию списка, которая проверялась отдельно, не включили: она
замедлила список в том же стендовом сценарии. Размер тела ответа указан
без сжатия, а задержка не включает сеть пользователя или рендер на телефоне.

```bash
cd tg-manager
python deploy/scripts/check_crm_read_path.py --pg-bin /usr/lib/postgresql/16/bin
```

## CRM: поиск и следующие страницы без лишнего пересчёта тегов

Список тегов принадлежит рабочей базе владельца, а не текущей странице.
Mini App загружает его при входе в CRM и обновляет после сохранения или
удаления клиента. При поиске, выборе тега и догрузке страниц он переиспользует
список, который уже есть на экране. Клиенты без параметра `facets=0`
по-прежнему получают теги в каждом ответе.

На том же локальном стенде с 5 000 контактами и 24 параллельными запросами
сравнены страницы по 50 контактов. Медианы трёх серий по 144 запроса:

| Сценарий | p50 | p95 | SQL на запрос |
| --- | ---: | ---: | ---: |
| Страница с повторным пересчётом тегов | 74,71 мс | 129,95 мс | 3 |
| Страница с уже загруженными тегами | 51,90 мс | 113,28 мс | 2 |

Для поиска, тега и страницы проверено совпадение контактов, порядка и
счётчиков с прежним ответом. Мобильный тест отдельно проверяет, что
опоздавший ответ поиска не подменяет новый, а панель тегов не пропадает.
Первое открытие CRM по-прежнему загружает теги, и выигрыш из таблицы на
него не переносится.

## Рабочие пространства: карточка под нагрузкой

Состав, роль запрашивающего и число действующих приглашений читаются одним
SQL-запросом. Он выбирает только активное пространство, в котором состоит
запрашивающий, и строит ответ из одного снимка БД. Формат ответа прежний.

Локальный PostgreSQL 16.16, 150 пространств по 20 участников, до 24
одновременных HTTP-запросов и пул из 6 подключений. По 144 запроса в каждом
из трёх прогонов; в таблице медианы показателей прогонов.

| Сценарий | p50 | p95 | SQL на запрос |
| --- | ---: | ---: | ---: |
| До правки | 21,53 мс | 38,46 мс | 5 |
| После правки | 10,66 мс | 21,73 мс | 1 |

Проверены совпадение ответа владельцу и наблюдателю, учёт только действующих
приглашений, отказ чужому и удалённому участнику, отказ на выключенном
пространстве. После отзыва доступа владелец и бывший участник проверены
параллельно. Это стендовый результат, без клиентской сети и рендера.

```bash
cd tg-manager
git show 77b4eca:tg-manager/services/mini_app_workspace.py > /tmp/workspace-before.py
python deploy/scripts/check_workspace_load.py --pg-bin /usr/lib/postgresql/16/bin \
  --previous-workspace /tmp/workspace-before.py
```

## Повтор создания рабочего пространства после потери ответа

Mini App использует один ключ на открытие формы. Если первый ответ потерялся,
повтор того же запроса возвращает уже созданное пространство. Запись ключа,
пространства и его владельца происходит в одной транзакции. Для разных
владельцев ключи независимы. С другими данными тот же ключ даёт конфликт; после
удаления пространства запоздалый повтор не создаёт его снова. Клиенты без
ключа остаются совместимы, но не получают защиту от повтора.

На одноразовом PostgreSQL проверены две серии по 24 одновременных запроса:
повторы после неиспользованного ответа и состязание первого запроса. В каждой
серии получено по одному ID и одной записи о владельце. Ошибка на записи
членства откатывает и ключ: следующая попытка с тем же ключом может завершиться.
Chromium отдельно проверяет, что после ошибки форма сохраняет поля, не
повторяет POST сама и отправляет тот же ключ при ручном повторе.

```bash
cd tg-manager
python deploy/scripts/check_workspace_create_retry.py --pg-bin /usr/lib/postgresql/16/bin
node deploy/scripts/check_workspace_recovery.mjs
```

## Конкурентная правка CRM и выход из рабочего пространства

Mini App отправляет версию открытой карточки вместе с правкой. Когда два
редактора сохраняют заметку из одного снимка, PostgreSQL принимает одну
запись, а второй запрос получает 409. Повтор устаревшего запроса не создаёт
дополнительной истории. Интерфейс оставляет черновик в форме, показывает
изменившиеся поля и даёт свериться с актуальной версией. Повторное сохранение
явное; старые клиенты могут сохранять без версии.

Выход участника и удаление владельцем теперь подтверждаются только при
реальном изменении. Мутация и запись в аудит коммитятся вместе; отказ аудита
откатывает изменение. На стенде при 24 параллельных повторах зафиксировано
одно действие, включая проверки отдельного выхода и удаления. В отдельной
гонке участника и владельца проверены согласованность и отказ постороннему.

## Проверка выпуска и варианты ускорения

Сценарий отката может потребовать таблицу через `--expect-added-table`.
На реальном локальном PostgreSQL проверено
`public.workspace_create_receipts`: отсутствовала на исходной версии,
появилась на чистой установке и при обновлении, осталась после возврата
старого кода. Тест не обещает обратимость произвольной миграции.

Отдельный тест индекса сортировки CRM на 20 000 контактов при 24
параллельных запросах дал смешанный результат: p95 поиска по нескольким
словам снизился с 142,74 до 82,67 мс, но первая страница и фильтр по тегу
замедлились примерно на 5–6 мс. Ответы совпали. Индекс не применён в
продукте; сценарий сравнения сохранён.

```bash
cd tg-manager
python deploy/scripts/check_crm_concurrent_edit.py --pg-bin /usr/lib/postgresql/16/bin
python deploy/scripts/check_workspace_leave_audit.py --pg-bin /usr/lib/postgresql/16/bin
python deploy/scripts/check_release_transition.py --pg-bin /usr/lib/postgresql/16/bin \
  --previous /path/to/125bb97-checkout/tg-manager \
  --expect-added-table public.workspace_create_receipts
python deploy/scripts/check_crm_order_index.py --pg-bin /usr/lib/postgresql/16/bin
```

## Матрица сравнения: что ещё нужно измерить

| Критерий | Как измерять |
| --- | --- |
| Доступность и деградация | Доля успешных запросов; коды и задержки при отключении БД; наблюдение снаружи сервиса |
| Восстановление | Время от разрыва БД или остановки процесса до первого устойчивого успеха; подсчёт потерянных изменений тестовых записей |
| Скорость под нагрузкой | p50/p95/p99 и доля ошибок на одинаковом наборе собственных тестовых записей и одинаковом числе активных пользователей |
| Выпуск и откат | Время до готовности, интервал недоступности, возврат версии и проверка совместимости схемы |
| Целостность и доступ | Подтверждение отсутствия утечки между тестовыми рабочими пространствами; восстановление только разрешённых данных |
| Наблюдаемость | Время обнаружения и время до полезного оповещения; проверка ложных тревог после восстановления |
| Цена эксплуатации | Стоимость одного и того же месячного профиля нагрузки; часы ручного обслуживания и типовые действия администратора |

Непроверенные сценарии не получают оценку. Следующий приёмочный прогон: измерить скорость сквозных операций с собственными тестовыми данными под нагрузкой. Не проводить эти проверки в боевой среде.

### Массовая правка: подтверждение после аварийной остановки PostgreSQL

На локальной одноразовой базе с синтетическими контактами:
`python deploy/scripts/check_bulk_contact_restart.py --pg-bin /usr/lib/postgresql/16/bin`.
Проверка входит в `check_fleet_publication.py`.

- Пакетный путь без ключа работает до и после добавочной миграции; миграция
  применяется повторно на стенде без ошибки.
- Подтверждённая заявка переживает аварийную остановку базы и восстановление
  соединений того же HTTP-приложения. Незавершённая резервация исчезает.
- Старая квитанция не перезаписывает более новое значение и не раскрывается
  другому владельцу. Повторная проверка квитанции не пишет контакты.
- При отказе базы запись и просмотр квитанции возвращают 503, не объявляют
  результат успешным или потерянным. Системный 500 остаётся для ошибок,
  которые не являются проверенным временным отказом связи с БД.
- Стенд печатает время восстановления в конкретном запуске и медиану
  проверки квитанции после него. Эти числа не сравниваются со скоростью
  конкурентов, Telegram или производственной инфраструктуры.

### Contact export: preserve scope and vCard fields (2026-12-04)

- Reliability: vCard 3.0 escaping and UTF-8 folding preserve structured names,
  company names and multiline notes through export and re-import. Legacy
  single-line cards still parse. This is not certification of every device or
  third-party contact manager.
- Access and contract: omitting the selection means all owned contacts;
  explicitly supplying no IDs returns 400, not the full directory. Repeated
  IDs produce one row, and IDs owned by somebody else are absent. Successful
  downloads carry `Cache-Control: private, no-store`. No new route or migration.
- Performance: one UUID array binds every selection size, with deterministic
  ordering for equal names. In 30 paired local PostgreSQL 16 queries on 5,000
  rows, for selections of 300–474 records, p50 was 2.42 → 2.09 ms and p95
  2.83 → 2.48 ms. A direct ANY variant was rejected (p95 19.52 ms in its run).
  This is query time only on synthetic data, not production or download speed.
- Evidence: signed local HTTP tests cover all three formats, authentication,
  no cache, empty/all/duplicate/foreign selections and the vCard return trip.
  Run `python deploy/scripts/check_contact_export_round_trip.py --pg-bin <bin>`.
- Standards: [RFC 2426](https://www.rfc-editor.org/rfc/rfc2426.html).
  [Google Contacts](https://support.google.com/contacts/answer/7199294) is a
  format/portability reference, not a direct Telegram operations competitor.
  Next comparison: import identical multilingual contacts into both, export
  the same subset and compare round-trip field preservation.

### Восстановление очереди личных уведомлений владельца

Стенд: `python deploy/scripts/check_owner_notification_outbox.py --pg-bin <bin>`.
PostgreSQL 16 на loopback, два синтетических получателя, отправка подменена.
До изменения четыре новых проверки воспроизводили дефекты; после все проходят.

- Надёжность: протухший захват больше не может удалить запись или перенести
  срок новой попытки. Проверены отдельно старый успех и старая ошибка.
- Задержка: зависший ответ раньше останавливал цикл до внешнего таймаута
  (стенд оборвал его через 1 с). С внедрённым таймаутом 50 мс другой получатель
  получает отчёт в пределах 1 с, а первый успешно получает его при повторе.
  Рабочий таймаут одной попытки — 10 с; это не сквозной замер в Telegram.
- Изоляция и нагрузка: с одной свободной ячейкой 24 конкурентные постановки
  раньше принимали 4 записи вместо 1 на стенде; теперь ровно 1.
  Блокировка одного получателя не мешает поставить запись другому.
- Контракт: паузы повторов и разнос доставки одному получателю сохранены.
  Не гарантируется ровно одна доставка при потере ответа Telegram после
  фактической отправки. Дополнительная цена постановки — транзакция и SQL
  для блокировки, без новых таблиц и миграций.
- Выпуск: 11 проверок очереди, из них 8 на настоящем PostgreSQL. Для оценки
  преимущества над другим сервисом нужен одинаковый стендовый профиль
  зависших ответов, доля доставленных отчётов и p95 времени их получения.

### Workspace join: safe retry and audit in the same transaction

Run `python deploy/scripts/check_workspace_join_receipt.py --pg-bin <bin>`.
This signs real Mini App HTTP requests against disposable PostgreSQL 16
and synthetic workspace members. No Telegram service is used.

- Repeat after a lost reply: 24 concurrent repeats of the same last-seat
  join gave 1 success and 23 false “invalid” responses before; now all 24
  confirm the same workspace, with one membership, one consumed seat and
  one audit event under the owner. Two different valid codes for one new
  user likewise consume one seat in total.
- If audit cannot be written, the membership and consumed seat roll back.
  The same controlled audit fault previously returned HTTP 200 and left
  one membership with no journal entry. Retry succeeds after recovery.
- An exhausted code doesn't add a new member. Expired codes and inactive
  spaces are rejected. An existing owner's valid repeat doesn't overwrite
  their role. No permission model, code lifetime, or database schema changed.
- Requests with a non-object JSON body return 400; temporary database unavailability
  returns 503 with retry guidance. The bot keeps the code form open on a
  failed confirmation. The admission lock covers only the target workspace.
- [Slack](https://slack.com/help/articles/360060363633-Manage-pending-invitations-and-invite-links-for-your-workspace)
  documents invite-link management and revocation as a collaboration
  reference. No comparative benchmark was run; test duplicate admission and
  audit completeness after an interrupted response with equivalent roles.

### Calendar integrity under accumulated history, 4 Dec 2026

Read-only: `python deploy/scripts/check_planner_calendar.py --pg-bin <bin>`.
The fixture signs Mini App requests against isolated PostgreSQL 16. No scheduler
or sender runs; nothing is sent or changed in Telegram.

- Two records due within 24 hours disappeared behind distant items and
  history in the previous view. Both are now in the first four rows, along
  with two still-pending overdue items. Expired time does not make a one-shot
  schedule vanish before processing, nor does it make that operation editable.
- Upcoming and terminal records have separate limits. The fixture has 464
  upcoming and 420 terminal records; the response includes 400 nearest
  pending/active items and 15 most recent results, with exact totals. The
  first screen labels incomplete coverage instead of implying it shows all.
- The “24 hours” count uses future waiting times only, and “Failures over two
  weeks” includes filtered history, not just displayed rows. A finished
  one-shot appears in history when its scheduled timestamp is recorded.
- Both queries remain owner-scoped. Malformed legacy repeat values are no
  longer fatal to the whole calendar. Ranking uses only IDs and metadata;
  the large bodies are joined after selecting the displayed records.
- Performance trade-off: 35 warmed HTTP reads in the synthetic fixture had
  p95 5.08 ms before and 10.91–15.10 ms in the first two new runs. The
  response grew from 215 to 415 rows; these are not equal-volume requests
  or production results. The verified improvement is completeness, not speed.
- [Buffer](https://support.buffer.com/en-us/articles/how-to-use-buffers-calendar-feature-FSSKbH32DN)
  is a reference for calendar views and failed-post visibility. No
  comparative result: test the same upcoming/finished mix and measure
  recall of the nearest items and time to find an action.

## Network Builder: atomic local topology creation, 4 Dec 2026

- The built-in template's project, nodes and connections are now one
  transaction. Incomplete inserts, including silent omissions, fail the
  request, with no project left behind. Before: an injected fault on
  the second connection returned HTTP 200 and left seven nodes and only
  one of six connections. After: HTTP 500, zero partial projects and a
  successful retry after restoring the fixture. A second connection
  could not read a half-built project while the writer was paused.
- Signed HTTP on disposable PostgreSQL 16: 24/24 parallel, independent
  graphs, no mixed connections or foreign data, 36 related tests passed.
  For the seven-node tree, 14 individual write statements became three
  batched writes within a transaction. With 35 sequential requests per
  version, p95 was 5.10 → 1.81 ms on this local stand, not production.
- No new migrations, no external deployment or Telegram actions. Plain
  empty projects and successful template response fields stay compatible.
  This is atomicity, not exactly-once retry when a success response is
  lost after commit.
- [AWS CloudFormation failure handling](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stack-failure-options.html)
  is a reference for explicit completion and rollback, not a Telegram
  competitor benchmark. Next comparable check: time to identify and safely
  recover the same failed graph creation, including a lost success reply.

From `tg-manager`: `python deploy/scripts/check_project_template_atomic.py --pg-bin /path/to/postgresql/bin`.

## Echo Vault: archive search during concurrent updates, 4 Dec 2026

- Search uses one bounded owner-scoped PostgreSQL cursor and counts the
  same read-only snapshot. On a 32,000-row fixture with 10% encrypted rows,
  pruning a recent row and inserting another after the first read skipped
  one of two true matches before, even though the API said it was complete.
  The new search found both. No plaintext index, new access, or migration.
- The scan ceiling is enforced exactly even between fetch blocks. A match
  is decrypted once, not twice. Result order and the Mini App contract stay
  unchanged. Concurrent changes are visible on the next search, not the
  current snapshot.
- Signed local HTTP, PostgreSQL 16: steady-state p95 572.39 → 297.66 ms over
  20 warmed queries per version, the same two results and 32,000 rows.
  Eight parallel reads completed on a six-connection pool and returned
  every connection. Anonymous and foreign archive requests were denied;
  80 related tests passed and 14 environment-dependent tests skipped.
- [Slack archive search](https://slack.com/help/articles/202528808-Search-in-Slack-Search-in-Slack-)
  is a comparison reference for finding known phrases. Superiority is
  unverified: compare recall and p95 under the same concurrent edits and
  archive size, and separately profile a fully encrypted large archive.

From `tg-manager`: `python deploy/scripts/check_vault_search_snapshot.py --pg-bin /path/to/postgresql/bin`.

## Network audience: count the person, not each bot subscription, 4 Dec 2026

- The dashboard's rolling 24h / 7d counts and daily audience chart use
  the same owner-scoped definition. Include a person if at least one of
  the owner's enabled, nondeleted bots has an active subscription; count
  their earliest recorded first touch across those bots, even if their
  earlier subscription was later inactive. This is about current network
  membership, not immutable historical acquisition after deleting a bot.
- On signed HTTP with disposable PostgreSQL 16, an example with four active
  people previously reported four newcomers in 24h and 6 in the weekly chart
  despite only 1 and 2 respectively. Corrected: 1 in 24h, 2 in 7d in both the
  tile and chart. Switching bots or having several subscriptions does not
  double-count a person. Disabled, deleted, and foreign bot data are excluded.
- 24/24 parallel reads preserved isolation. Anonymous reads were denied.
  An unavailable required table returned HTTP 500 without false zero counts
  or raw database details, and recovered after restoration. Strict reports
  preserve the original database error for server diagnostics. Existing keys
  unchanged; no migrations, new permissions or Telegram calls.
- Cost of accuracy: with 60,000 owned plus 600,000 foreign subscription rows,
  25 warmed signed GETs per route on the local stand gave p95 32.99 → 36.48 ms
  for the summary and 27.36 → 34.36 ms for the 7d chart. An earlier fixed run
  was noisier (56.04 and 48.18 ms). This is a correctness result, not a speedup.
- [GA4 user metrics](https://support.google.com/analytics/answer/12253918)
  is a reference for distinguishing unique newcomers from returning users,
  not an identical current-membership metric or a competitor benchmark.
  Next: measure the same known-identity fixture at larger owner volumes,
  including simultaneous acquisition and changes in bot membership.

From `tg-manager`: `python deploy/scripts/check_network_audience.py --pg-bin /path/to/postgresql/bin`.

## Phone media: an expired attachment no longer blocks other owners, 4 Dec 2026

- Upload admission uses the owner's unexpired files, not whether old rows
  have been removed. A successful upload cleans at most 16 oldest eligible
  rows and skips rows already locked by another transaction. The existing
  owner lock still serializes count and byte quotas within the owner.
- Signed multipart HTTP on disposable PostgreSQL 16, 4,096 expired
  small objects and one locked old row: before, 0/12 independent uploads
  finished in the two-second lock window; after, 12/12 finished before
  release. p95 on this fixture was 2,012 ms including the imposed hold
  versus 164 ms. This measures isolation under a specific fault, not
  normal latency or performance with 20 MB videos.
- The returned link retrieves exactly the uploaded bytes. A locked but
  expired object is already 404. For a link sampled with 12 seconds of
  lifetime left, the response's cache limit changed from 86,400 to
  10 seconds and requires revalidation once stale. The HTTP clock budget
  includes the database read. Previously cached responses cannot be recalled.
- Concurrent requests respected both per-owner limits, while a locked
  expired file did not fill the owner's quota. Anonymous uploads and
  unrelated file types stayed denied. No migration, new access, or
  Telegram calls. Physical cleanup still advances on successful uploads;
  large-file loading and eventual cleanup with no writers were not measured.
- [S3 object lifecycle](https://docs.aws.amazon.com/AmazonS3/latest/userguide/troubleshoot-lifecycle.html)
  is a reference for separating expiry eligibility from physical cleanup,
  not a like-for-like comparison. Next: compare sustained uploads and
  cleanup lag on identical video sizes and storage quotas.

From `tg-manager`: `python deploy/scripts/check_media_upload_isolation.py --pg-bin /path/to/postgresql/bin`.

## Operation history: target errors and launch retries are different, 4 Dec 2026

- CSV and JSON use the same recorded target errors as the operation card.
  Internal diagnostic entries are excluded. A recovery with three retries
  and zero target errors no longer says three errors; two recorded target
  errors with zero retries no longer say zero. CSV and JSON preserve
  the retry count separately. Counts describe records, not distinct
  targets if multiple error records exist for one target.
- JSON data and total come from a single PostgreSQL statement. In a signed
  HTTP fixture inserting after the row query, the original response
  returned 3 rows of 4 with no truncation; now it returns 3 of 3 and the
  next response sees 4. Exactly 50,000 is complete; with 50,001 records the
  CSV contains the latest 50,000 plus a visible warning in the file itself.
- Ordering stays stable on equal timestamps, with an additional
  CSV column for retries and a more specific error label. An anonymous
  request was denied; the foreign project was hidden; parallel exports
  did not mix owners. The CSV escaping behavior remained intact.
- Batched error counting only joins logs against the selected rows.
  With 5,000 operations and 15,000 log rows on PostgreSQL 16, 25 warmed
  signed requests per format gave p95 47.83 → 53.41 ms for CSV and
  52.80 → 65.79 ms for JSON. An initial per-row aggregation prototype gave
  69.35 / 87.16 ms and was not used. This is a correctness change,
  not a production latency claim. No migrations or executed operations.
- [GitHub audit log export](https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-security-settings-for-your-organization/reviewing-the-audit-log-for-your-organization)
  is a reference for scoped CSV/JSON evidence and explicit limits. No
  comparative result. Next: validate time and completeness on the same
  history volumes and concurrent writers, especially with a larger log table.

From `tg-manager`: `python deploy/scripts/check_ops_export_evidence.py --pg-bin /path/to/postgresql/bin`.

## Editorial resource feed: one version for the page, total and filters, 4 Dec 2026

- The saved-source feed now uses one PostgreSQL statement for the page,
  exact total, available sources and editorial topics. It ranks from one
  topic match per item and serializes only the requested slice (up to 100).
  Orders, filters, item fields and page metadata remain compatible.
- Signed HTTP on disposable PostgreSQL 16: after a source was removed
  between reads, the old response contained 1 of 2, new filter chips and
  an unusable “more” indicator. Now that in-flight request returns 2 of 2
  with the old filters and no next page. The next request returns 1 of 1
  with the new filters. The integration regression revokes all references
  and catches the original 0 rows / 2 total mismatch.
- Four database round trips became one. 6,000 saved items, 20,000
  foreign rows, 20 topics, 60 owned sources, 30 items per response,
  five warmups and 25 timed requests per mode. Local p95: “Added”
  452.76 → 369.28 ms, “For work” 635.68 → 383.55 ms. A single-query
  prototype that still matched each topic separately for display and
  ranking gave 398.86 and 498.33 ms respectively. Not a production result.
- 24/24 signed parallel reads showed the correct owner's sources.
  Anonymous access stayed denied; a failed read stayed HTTP 500 rather
  than claiming an empty feed and recovered on the next healthy read.
  No migrations, access changes, AI calls or Telegram requests.
  104 targeted regressions passed. A separate static ownership test
  still reports the same two pre-existing findings on parent and candidate;
  the feed's runtime isolation test covers the actual signed GET.
- [Feedly's filters and article deduplication](https://docs.feedly.com/docs/personalization-reading-experience)
  are a feature reference, not a comparison of identical datasets.
  Next: measure review time and missing/duplicated items with live changes
  between pages. Each response is consistent, but offset pagination
  across separate requests can still shift when new items arrive.

From `tg-manager`:
`python deploy/scripts/check_resource_feed_snapshot.py --pg-bin /path/to/postgresql/bin`.
Copy the script to the parent checkout and add `--baseline` to reproduce the old result.

## My Data archive: bounded table reads, 4 Dec 2026

- A signed export still returns one ZIP with JSON arrays from a single
  read-only repeatable snapshot, with the same owner selection and row
  counts for Mini App and bot. It now processes 128 rows per fetch, instead
  of loading, serializing and compressing an entire table on the server loop
  in one go. The compressed archive is still buffered in memory.
- Disposable PostgreSQL 16, one signed download, 12,001 owned rows at
  approximately 4 KiB each and a 28 MB ZIP: the largest observed 5 ms
  heartbeat delay fell from 2,184 to 42 ms; peak Python process RSS fell
  from 203 to 125 MiB. End-to-end 2,330 and 2,308 ms on those runs,
  respectively; this is not evidence that downloading is faster.
- A strict JSON parser now reads a PostgreSQL nonfinite metric as a
  descriptive string rather than rejecting the whole file. The HTTP
  response opts out of caching. ZIP integrity and exact row membership
  checked, including the end of the last partial batch; 12 parallel
  small downloads were owner-isolated; anonymous download rejected.
  A deliberately missing fixture table after data had been assembled
  returned an error without a partial archive and recovered on retry.
  17 related regressions passed including disposable PostgreSQL. No
  migration, production reads, or Telegram calls.
- [Slack JSON exports](https://slack.com/help/articles/220556107-How-to-read-Slack-data-exports)
  are a reference for portable archives, not a direct measurement.
  Next: measure memory and responsiveness with several simultaneous
  large archives and assess bounded background generation.

From `tg-manager`:
`python deploy/scripts/check_owner_archive.py --pg-bin /path/to/postgresql/bin`.
Copy the script to the parent checkout and add `--baseline` for the old result.

## Owned project search: exact hit, validated detail and truthful coverage, 4 Dec 2026

- Search across Infragram now includes the owner's projects, sorted with an
  exact case-insensitive title first, followed by recent matches. One tap
  opens the same project detail already used by the home screen. The signed
  result for an exact title with literal underscore and percent went from no
  project hits to six shown of eight, exact first despite newer near-matches.
- Each category reads one extra row to determine whether to show more. At
  exactly six matches no expansion is offered; with eight, expanding shows
  all eight. At the maximum the UI asks for a narrower query if results
  remain. No count of unseen results is invented.
- PostgreSQL 16: 16 parallel signed reads across two owners with identically
  named projects, zero cross-owner matches. The detail ID opened for its
  owner and was denied for the other; anonymous search denied. A simulated
  failed project read preserved matching operations and recovered. In
  Chromium production lazy, failure with no matches displays the failed
  category and retries; an earlier failure in A→B→A cannot replace newer
  results. Opened the correct project on 320 dark, 390 light and 1,280 dark.
- Local p95 over 30 warmed signed reads with 2,000 unrelated owned projects
  and 10,000 foreign near-matches: 1.41 → 4.31 ms, six → seven database
  queries. This buys a missing lookup, not faster HTTP. No schema migration
  or Telegram actions; both gzip budgets passed.
- [Notion workspace search](https://www.notion.com/help/search) is a reference
  for finding a named artifact and opening it directly. No comparable
  measurements; next measure time and wrong openings for locating one
  project among similarly named entries on a real phone.

From `tg-manager`: `python deploy/scripts/check_find_project.py --pg-bin /path/to/postgresql/bin`
and `node deploy/scripts/check_find_project_dom.mjs`. Copy the Python script
to the parent checkout and add `--baseline` to reproduce the old search.

## Backup restore: preserve column identity across table rebuilds, 4 Dec 2026

- Recovery and its dry run bind PostgreSQL COPY to the archived CSV column
  names, rather than to the current physical order. Quoted names (commas,
  quotes and line breaks) parse as one column each. Invalid, empty or
  duplicate header names are rejected before database access or backup
  delivery. The archive format has not changed.
- A catalog check compares column sets for present tables before modifying
  the destination. A rename, addition or removal is reported by the dry
  run; the actual restore refuses an incompatible set before truncation.
  Restore into a compatible schema, then apply migrations. Tables absent
  from the destination retain their existing explicit skipped behavior.
- Disposable PostgreSQL 16, 49 tables, 2,882 rows: after a two-column
  rebuild changed the physical order, the old dry run was green but
  restored all four cells into the wrong columns; now 4/4 are correct.
  After renaming a column, the old dry run was still green; now it flags
  the incompatible table. The rejected restore left both the renamed
  table's rows and a sentinel in another table unchanged. No drill
  schema remained after rollback.
- The schema check went from 49 catalog lookups to one. With two warmups
  and ten timed dry runs on this local fixture, p95 was 65.92 → 57.26 ms.
  The test did not benchmark large archives or restore durations in a
  production environment.
- [PostgreSQL COPY](https://www.postgresql.org/docs/current/sql-copy.html)
  is the native reference for naming input columns. This is recovery
  correctness evidence against the previous implementation, not relative
  product performance. Next check very large fields and full recovery
  on a schema with representative foreign keys in a disposable target.

From `tg-manager`: `python deploy/scripts/check_backup_column_mapping.py --pg-bin /path/to/postgresql/bin`.
Copy the script to the parent checkout with `--baseline` to reproduce.

### 2026-12-04: Archive conversation report under load
- The signed archive analytics endpoint now returns one aggregate row from one
  statement snapshot, replacing application-side copying/sorting of every
  message. First reply, median reply latency, message and dialogue counts,
  UTC peak hour, and five top peers are preserved against an independent
  Python oracle. Ties now sort by chat ID; peer names use the latest known
  in-window label. Null, future, and out-of-window timestamps do not count.
- With 120,000 synthetic messages in 500 conversations, 15 sequential HTTP
  reads after 3 warmups on disposable PostgreSQL 16: DB rows sent to app
  120,000 → 1/request; HTTP p50 563.82 → 139.67 ms, observed p95 (max of
  15) 693.70 → 206.20 ms; max sampled event-loop excess 504.79 → 1.15 ms;
  application process peak RSS 256.3 → 170.4 MiB (excludes DB server).
  Not measurements of Telegram, production load, or tail behavior at scale.
- Sixteen concurrent signed reads by two owners sharing a chat ID retained
  per-owner counts and names. Explicit cross-owner request denied. Backend
  failure: false 200/zero → truthful 503; next valid read works. Empty archives
  still return 200/zero. Success responses are private/no-store. 63 related
  tests including disposable PostgreSQL, no Telegram calls or live data.
- Run `PYTHONPATH=. python deploy/scripts/check_vault_report.py --pg-bin <pg-bin>`
  inside tg-manager; copy the script to the parent checkout for `--baseline`.
  [Zendesk first reply time](https://support.zendesk.com/hc/en-us/articles/4408821871642-Understanding-ticket-reply-time)
  is a reference, not a comparative result (ticket vs. dialogue). Next:
  sustained concurrent reporting and DB CPU/IO, under the same dataset and SLO.

### 2026-12-04: Evidence for owned channel search positions
- The channel ranking reader returns stable pages (default and maximum 500)
  with exact totals, including an empty page past the end. Owners only see
  tracked keys whose channel is still in their own registry. Counts and
  current/previous observations are read from one PostgreSQL snapshot.
- Timestamp and position now travel together, with deterministic ID tie
  breaking. Reject future-dated, invalid and wrong-resource observations
  on read. The API distinguishes `never_measured`, `unpositioned` (stored
  row with no position), and `position_recorded`. Legacy empty results can
  also represent a transport failure; `unpositioned` is not proof the
  channel was absent from Telegram. A storage error returns 503, not 200
  with no keywords. Success is private/no-store.
- Disposable PG16: 720 of 720 accessible via API pages instead of 500 of
  720; future outlier #1 ignored, equal-time samples #3/#5 stay ordered;
  sixteen signed two-owner reads with overlapping IDs, only own keys.
  15 requests after three warmups, first 500 rows: p50 6.52 → 7.80 ms.
  This is a correctness and coverage gain, not a speed claim.
- Reproduce `PYTHONPATH=. python deploy/scripts/check_channel_rank_evidence.py --pg-bin <pg-bin>`;
  copy to parent with `--baseline` for comparison. No Telegram search executed,
  no changes to check scheduling or ranking tactics.
- Next UI: connect page navigation and put the evidence label and timestamp
  on each row; existing Mini App still reads the first page. For a comparison,
  [Search Console's performance reporting](https://support.google.com/webmasters/answer/17010961)
  is an evidence-interpretation reference, not a Telegram ranking benchmark.

### 2026-12-04: One consistent project card snapshot
- The network builder detail loads its project, owned resource availability,
  topology, and the last 30 history events in one owner-scoped statement.
  Temporary database failure returns 503 rather than “project not found”.
  Existing notes and exact Telegram IDs are preserved. Historical corrupted
  edges outside the project's nodes are excluded from the drawn graph; their
  count is exposed separately in the response (`unresolved_edges`).
- In a disposable PG16 run, pause the old read after nodes, commit a node and
  edge removal plus the audit row in another transaction, then allow the old
  GET to complete. Old: node still shown, edge absent, detach already in
  history. New: either all old or all new; the next GET shows the committed
  change. Cross-owner GET returns 404, another owner's catalog object remains
  unavailable, 503 fault/recovery checked on the signed read route.
- 600 nodes and 599 valid edges: database calls 8 → 1, HTTP p50 8.93 → 7.91 ms
  (15 warmed sequential signed reads, disposable environment). An initial
  JSON-aggregation approach took 14.94 ms; the final typed row stream avoids
  serializing the same graph twice. No production load/tail claim.
- Reproduce with `PYTHONPATH=. python deploy/scripts/check_project_snapshot.py --pg-bin <pg-bin>`;
  copy the script to the parent checkout with `--baseline`. Eight related
  PostgreSQL and route tests passed. Only synthetic local metadata was used.
- [Kubernetes collection consistency](https://kubernetes.io/docs/reference/using-api/api-concepts/)
  is an engineering reference, not a direct product comparison. Next useful
  workflow: page the project catalog and let the operator hide resources
  already linked to the current project.

### 2026-12-04: Post templates survive stale tabs
- The post-template list returns an exact count, rows and content revisions
  from one owner-scoped statement. A failed read returns 503, not an empty
  template library. Literal searches and legacy list fields remain supported.
- A Mini App save binds the edited text to the revision it started from.
  With two tabs of the same owner, distinct saves for one revision now yield
  one 200 and one 409, instead of two successes and a silently lost edit.
  Retrying an already applied result performs no second UPDATE. Non-text
  fields, such as stored buttons, are preserved. The older unversioned
  API contract is maintained; this guard applies to versioned saves.
- A rejected editor retains the unsaved text. “Save copy” stores that text
  separately without replacing the current template. No messages or content
  are sent. Browser checks used production lazy assets at 320 dark,
  390 light and 1280 dark. Gzip 919,547 / 186,887, both strict caps pass.
- Reproduce on disposable PG16 with `PYTHONPATH=. python deploy/scripts/check_post_template_revision.py --pg-bin <pg-bin>`;
  and Chromium with `node deploy/scripts/check_post_template_revision_dom.mjs`.
  Copy scripts to the parent with `--baseline` or `TPL_BASELINE=1`.
- [WordPress post revisions](https://make.wordpress.org/support/user-manual/posts/post-revisions/)
  is a recovery reference, not a comparative result. Infragram now prevents
  silent overwrite; it does not yet store a user-visible template version history.

### Echo Vault: composer and delayed conversation reads (2026-12-04)

Run `node deploy/scripts/check_vault_draft_isolation_dom.mjs` in `tg-manager`
with Chromium and Playwright; `VAULT_BASELINE=1` against 097ed02 reproduces the
original cross-chat draft and history. The production lazy build is served to
three synthetic viewports (320 and 390 mobile, 1280 desktop); all non-fixture
requests are blocked. Check separate drafts, old first page and older-page
responses, rapid duplicate pagination, delayed personalization, one mocked
reply per press sequence, successful and failed delayed replies, and no owner
draft in a read-only foreign archive with the same chat ID. Drafts deliberately
stay only in the opened Mini App; there is no synchronization or storage after
closing or reloading it. No Telegram send or production permission test.

### Поиск публикаций через календарь (2026-12-04)

«Запланировано → Поиск публикаций» находит свои записи постановки публикаций
в каналы по названию, тексту и точному ID. Периоды: в планах и в работе, либо
запуски за 14 дней. Граница поиска не зависит от размера списка календаря.
Здесь нет поиска рассылок, новых изменений расписания или отправки.

`PYTHONPATH=.:deploy/scripts python deploy/scripts/check_planner_publication_search.py
--pg-bin <postgres-bin>` поднимает подписанный HTTP API с одноразовым PostgreSQL.
Один и тот же набор: на 5753e99 (`--baseline`) из двух далёких записей нет обеих;
после поиска видны 2 из 2. Дополнительно: 74 результата — страницы 30+30+14,
чужой владелец и 16-дневная запись закрыты, специальные символы ищутся
буквально, расширенный ID не округляется. Статус 503 не считается пустотой.
`node deploy/scripts/check_planner_publication_search_dom.mjs` проверяет
320/390/1280 px, запоздавший ответ, смену периода, повтор после ошибки и
точный переход в историю операции. Трафик Telegram не использовался.

### Поиск по полному каталогу подключённых ботов (2026-12-04)

«Мои боты → Поиск по всем своим ботам» ищет имя, основной или записанный
дополнительный username и точный ID. Фильтр «Включены / На паузе» отражает
настройки Infragram, не доступность Telegram. Результат открывает штатную
карточку бота. Локальные срезы списка и выбор для других действий не
меняются. Удалённые и чужие боты скрыты; никакого сканирования Telegram,
сбора токенов и рассылок этот путь не запускает.

На одинаковом браузерном стенде псевдоним за первыми 500 карточками раньше
не открывал бота, теперь открывает его карточку без подгрузки списка.
`deploy/scripts/check_owned_bot_catalog_dom.mjs` проверяет три ширины,
состояние паузы, отложенный ответ и повтор ошибки (для прежней ветки:
`BOT_CATALOG_BASELINE=1`). `deploy/scripts/check_owned_bot_catalog.py --pg-bin
<postgres-bin>` проверяет подписанный HTTP через реальный PostgreSQL:
1600 совпадений, точный ID, отсутствие чужих и удалённых записей, честный
503 при отказе чтения. Стартовый архив Mini App не скачивает отдельный
модуль поиска до действия пользователя.

### Cloud manifest on large owned file lists (2026-12-04)

- Signed `/api/miniapp/cloud/files` for a 500-file page used 502 database
  queries on parent 27463b7: page, total, then one durability read per file.
  Now the page and exact total share a snapshot. A second bounded query
  calculates replica evidence for that owner's page only (no query for empty
  pages). No file reads, writes, downloads or Telegram calls are added.
- Reproduce: `PYTHONPATH=. python deploy/scripts/check_cloud_manifest_page.py --pg-bin <pg-bin>`.
  Run the same script with `--baseline` from the parent tree. Disposable
  PostgreSQL 16.14, 620 files per owner, two owners, 500 entries requested:
  502 → 2 queries, p95 242.70 → 27.53 ms over 16 serial reads; an eight-read
  burst gave 381.07 → 252.12 ms. Other suites were running on the same
  machine; absolute timings are not production estimates.
- Signed reads return all 620 files as 500+120 with stable numeric ordering.
  Offset at the end still returns the correct total. Existing zero-replica
  evidence stays zero; if the bounded diagnostic query fails, the list stays
  available and the evidence is null, not zero. Failure of the primary
  manifest returns 500 rather than an empty list. No changes to restore or
  access authorization.

## Restart after Telegram accepted a network creation

A network channel or group now records its outstanding creation in PostgreSQL
before requesting the Telegram write. Losing that reply leaves the affected
node blocked across different operation IDs and restarts; it is not silently
put back into the create set. An explicit, typed refusal clears the reservation.
Existing pacing, account limits and the plan acknowledgment are unchanged.

The plan offers “Сверить узел”. A user can choose an existing catalog entry
with the correct type and the same owned creator account, then confirm the
exact unrounded ID. The binding and audit are atomic; concurrent confirmations
record one audit entry. The new preview proposes only still-missing resources.
The resolver never sends a Telegram write and does not auto-launch the plan.
If the catalog has no verified resource, the plan remains blocked until the
owner refreshes inventory and can establish what happened. This pass covers
channels and groups, not automatic bot creation or community/forum recovery.

- Disposable PostgreSQL and synthetic Telegram acceptance followed by a worker
  crash: baseline 3 Telegram creations for 2 nodes; candidate exactly 2 after
  reconciliation and a fresh plan. 32 concurrent reservations granted 1.
- Signed HTTP refuses another owner, another executor, a mere administrator,
  missing evidence, or confirmation while the deployment is active. Two
  confirmations bind once. A failed cross-post rule write is not counted.
- Production lazy Chromium at 320 dark, 390 light and 1280 dark: cancellation
  sends 0 writes; confirmation binds 1 exact ID and schedules 0 deployments.
  Full common gzip 919456 → 919463 of 919552 bytes; first page
  186870 → 186886 of 187392. Optional plan module: 1371 bytes gzip.
- Adjacent benchmark: [Terraform imports an already existing resource into a plan](https://developer.hashicorp.com/terraform/language/import/single-resource).
  No competitive speed claim. Next: compare time to recover from a lost reply
  with matched fault injection, or measure with permission on an isolated
  Telegram staging project. No live Telegram calls were made here.

Re-run from this directory:
`python deploy/scripts/check_network_creation_recovery.py --pg-bin /path/to/bin`
and `node deploy/scripts/check_network_creation_recovery_dom.mjs`.

## Exact public address for owned channels and groups

In the factory and Geo Network, “Точный @ без замен” uses the explicit
template without rearranging words, truncating, or adding fallback suffixes.
Factory variables include `{{INDEX}}` and `{{INDEX:02}}`; Geo Network also
accepts `{{CITY_SLUG}}` and `{{COUNTRY_CODE}}`. In-plan case-insensitive
duplicates and invalid rows prevent submission rather than altering the plan.
The initial preview is a format check, not a proof of Telegram availability.
The server rechecks the owned account selection and saves the exact planned
addresses. If Telegram declines an address, the resource stays without a new
public address; the failure is recorded rather than trying alternatives.

- Signed HTTP fixture: four displayed addresses equal the exact worker list;
  duplicate formats and combined promotion settings do not enter the queue.
  Synthetic two-city planning keeps the zero-padded index unchanged.
- Real disposable PostgreSQL with Telegram stub: the worker tried exactly
  `Brand_01` and `Brand_02`; a refusal on the first left it private and did not
  alter the selected address of the second. No live Telegram checks.
- Chromium, production lazy build at 320 dark, 390 light and 1280 dark: exact
  draft, stale preview rejection, cancellation with no submission, and exact
  confirmed body. Gzip full 919303/919552; initial 186901/187392; optional
  preview asset 1158 bytes.
- [Telegram's username rules](https://telegram.org/faq#usernames-and-t-me)
  are the platform benchmark, not measured competitor superiority.

From this directory: `node deploy/scripts/check_exact_username_factory_dom.mjs`
and `pytest tests/test_strict_username_format.py`.

## One active deployment per owned project

The ordinary client retry window is not the lifetime of a project deployment.
A request for the same owned project and same confirmed parameters now reuses
the active operation even if it was queued 18 minutes ago. A different
executor, approval, or scheduled time cannot silently start a second deployment
while the project is occupied. This is serialized per owner and project; another
project or owner is not locked out. Reconciliation uses the same active-state
definition, including scheduled and waiting-for-approval entries.

Disposable PostgreSQL with the full repository schema: the baseline accepted a
second queue entry for a still-running legacy deployment after the retry
window. The candidate reused the first operation in 32 concurrent requests
across running, paused, scheduled and waiting-for-approval states; a different
owner/project and a fresh launch after terminal failure were not suppressed.
The existing strict signed-project confirmation test still passed. No live
Telegram requests were involved.

Adjacent benchmark: [AWS Step Functions standard workflow start semantics](https://docs.aws.amazon.com/cli/latest/reference/stepfunctions/start-execution.html).
Compare duplicate rows and time to receive the original operation identifier
under concurrent replay; no comparative performance claim.

### Геосеть: порядок ключей и проверяемый выбор @

- Подстановки географии переставляются целиком. Шаблон может быть слитным
  (`news{{CITY_SLUG}}`) или содержать подчёркивание; длинный адрес обрезается
  только после подстановки и перестановки. План показывает предполагаемый @
  текстом, а ссылку делает только для подтверждённого адреса.
- В режиме перестановки на подтверждённый конфликт сначала пробуются чистые
  порядки, затем варианты с одним коротким знаком. Не более восьми запасных
  адресов; они не пересекаются с основными адресами других целей плана.
  Ошибка сети и FloodWait не разрешают переход к новому имени. Точный @,
  старые планы и обычные сценарии без перестановки не получают этот перебор.
- Выбор окончания бота (`bot` или `_bot`) входит в сохранённый план и
  сохраняется у запасных адресов. Проверяемые повторы идут в одном диалоге
  BotFather; новый режим не меняет аккаунт после FloodWait. В каталоге
  показывается подтверждённый адрес, а не первоначальная догадка.
- Регрессии: шаблон без разделителя; составной город; граница длины;
  резерв соседней цели; две формы окончания; подтверждённый конфликт,
  неизвестный ответ и ограничение BotFather. PostgreSQL и браузерные
  сценарии используют синтетические ответы, без живых действий Telegram.

### Общая фабрика: один вход и проверяемые настройки

- Один вход открывает шесть исходных форм: канал, чат или бот × обычная
  фабрика или Геосеть. Это те же поля и обработчики, а не укороченная копия;
  выбор режима и отмена не запускают операцию.
- Обычный предпросмотр и очередь используют один детерминированный план
  @. Основные адреса зарезервированы раньше запасных, строгий режим работает
  по-прежнему, а запасные варианты разрешены только после явного конфликта.
- Обычная фабрика новых ботов передаёт оба описания и выбранную экосистему.
  Создание подтверждается раньше оформления; ошибка профиля остаётся
  предупреждением и не создаёт второго бота при повторе. Каталог не может
  перезаписать бота другого владельца. Режим регистрации готового токена
  не считает отказ Telegram успешным применением поля.
- Стенд: Chromium 320/390/1280, шесть переходов и без записей при навигации.
  HTTP: совпадение предпросмотра и очереди для каналов, чатов и ботов.
  PostgreSQL: принятый запасной адрес, явный отказ одного поля, попытка
  второго, сохранённая экосистема и одно создание при двух прогонах.
  Telegram и BotFather заменены синтетическими ответами.
- Нативные команды Telegram и старые задания сохраняют прежние входы;
  обновление этих команд не входит в выпуск Mini App.

### Подтверждение в Фабрике и Гео-сети

- Подтверждение привязано к видимой форме и её точным настройкам.
  Двойное нажатие открывает один вопрос; изменение адреса, состава либо
  другого параметра требует подтвердить снова. Ответ от закрытой формы
  не очищает новые настройки и не открывает старую карточку.
- Обычная Фабрика каналов, чатов и ботов не запускает укороченную партию, если
  часть выбранных аккаунтов стала недоступна или не принадлежит владельцу.
  Проверяются все ID и рабочие сессии. Квитанция очереди сохраняет точный ID.
- Во всех режимах создания Гео-сети подтверждение сохраняет только черновик
  и открывает полный план; отдельно можно осознанно запустить исполнение.
- Chromium: 320/390/1280, production lazy, синтетический сервер. Проверено:
  два нажатия → одно подтверждение; изменение после вопроса → ноль POST;
  повторное осознанное подтверждение → один POST, без живого Telegram.
  В PostgreSQL проверены чужой, неактивный и заблокированный аккаунты,
  точное число/порядок и строковая квитанция. Сравнения с конкурентами нет.

### Журнал не переезжает в другую операцию

- Раньше задержанный ответ журнала A мог подменить содержимое карточки B.
  Новая карточка сразу показывает статус, а журнал загружается отдельно.
  Старый ответ и старый поисковый запрос не меняют новый экран.
- Ошибка журнала видна в самом блоке. Повтор чтения журнала не запрашивает
  повторно карточку и не перезапускает операцию. Строки источника, выбор
  фильтра при обновлении и переход по точному идентификатору сохраняются.
- Chromium production lazy: 320/390/1280, два состояния темы, задержанный
  ответ A, два поисковых ответа в обратном порядке, ошибка и повтор без
  второго чтения карточки, 0 записей операций. Отдельный синтетический
  сценарий сохраняет точный длинный ID в маршруте и заголовке. PostgreSQL
  проверяет принадлежащие владельцу карточку и журнал с одинаковым ID,
  доступ другого владельца запрещён. Превосходство над другими сервисами
  не измерено.

### Вложения с телефона: повтор после потерянного ответа (2026-12-05)

- Если сервер принял фото или видео, но ответ не дошёл, повторный выбор того
  же файла в течение 10 минут возвращает ту же ссылку. Квота не списывается
  второй раз, срок ссылки не продлевается. Сравнение идёт по содержимому,
  а не по имени файла, только внутри кабинета владельца. Параллельные
  загрузки по-прежнему сериализуются в пределах одного владельца.
- Стенд HTTP + отдельный PostgreSQL: шлюз подменил успешный ответ на 502
  после сохранения, затем 12 параллельных повторов файла около 2 МиБ.
  13 ссылок и 26 МиБ → 1 ссылка и 2 МиБ полезных данных (без учёта WAL
  и служебных страниц). Один парный локальный прогон: p95 повторов
  540 → 79 мс, не прогноз скорости мобильной сети; файл всё ещё передаётся.
- Отдельно проверено: другой владелец получает свою ссылку, изменённые
  байты не заменяют прежнее вложение, повтор работает при полной квоте,
  ссылки из старой версии читаются. Миграция добавляет nullable-поле без
  переписывания прежних файлов; старый INSERT остаётся совместим.
- Прогон: `python deploy/scripts/check_media_upload_isolation.py --pg-bin /path/to/postgresql/bin`
  и `tests/test_media_uploads_postgres.py` с отдельным PostgreSQL.
  [Ориентир Cloudinary](https://cloudinary.com/documentation/upload_images#avoiding_duplicate_uploads)
  предотвращает дубли по идентификатору; сравнительный замер не проводился.

### Гео-сеть: атомарное сохранение с подтверждённой экосистемой (2026-12-05)

- План, цели и связь с экосистемой записываются одной транзакцией.
  Чужая или удалённая экосистема отклоняется до записи; сбой на записи
  связи откатывает и сам план, и его цели. Сохранение ничего не запускает
  в Telegram.
- В окне повтора создание того же плана в той же экосистеме возвращает
  исходный ID. Другая экосистема и вариант без связи не смешиваются друг
  с другом. Старые корректно привязанные планы можно переиспользовать:
  проверяется уже записанная связь, а не новое поле формата.
- HTTP + отдельный PostgreSQL: при 12 параллельных одинаковых запросах
  записан один план с двумя целями. Из трёх разных назначений раньше
  получался один общий план, теперь три независимых. При одном отказе
  доступа и одном искусственном сбое записи раньше оставались два плана,
  теперь ноль. Запусков операций — ноль.
- Стенд: `tests/test_geo_plan_ecosystem_atomic_postgres.py`; на предыдущей
  версии тот же замер с `GEO_LINK_BASELINE=1`. Ускорение не подтверждено.
  [Ориентир Stripe](https://docs.stripe.com/api/idempotent_requests)
  различает повтор и изменённые параметры; это аналог принципа API,
  а не прямой конкурент или сравнительный замер.

### Гео-сеть: назначение не подменяется при запуске и удалении (2026-12-05)

- Обычный и смешанный план сохраняют подтверждённую экосистему в поле,
  которое читает исполнитель. Для ранее сохранённых планов поддерживается
  одна однозначная связь. Ресурс не попадает в последний открытый проект
  по умолчанию. Существующие каналы смешанного плана не меняются.
- Запуск Mini App и удаление экосистемы сериализуются по её строке.
  Если первым принят запуск, удалить экосистему нельзя до окончания или
  остановки. Если первым прошло удаление, новый запуск возвращает конфликт,
  не ставит задание. Уже принятая квитанция доступна после окончания и
  удаления. Черновик и цели остаются, живые связи удаляются.
- Подписанный HTTP и PostgreSQL: проверены оба порядка гонки сохранения и
  оба порядка гонки запуска, чужой доступ и локальное зачисление. После
  удаления число висячих связей в паре планов: 2 → 0; повтор смешанного
  плана с удалённым назначением: 200 → 404. Тест ставит только синтетическое
  задание, ни один исполнитель Telegram не запускается.
- Замер `EXPLAIN ANALYZE` для обратного поиска среди 60 000 связей на одном
  стенде: 2,97 мс полное сканирование → 0,04 мс с индексом. Это замер
  запроса, не всего API. Стенд: `tests/test_geo_destination_postgres.py`;
  базовая версия с `GEO_DEST_BASELINE=1`. Схема добавляет только индекс.
- [Ориентир Kubernetes](https://kubernetes.io/docs/concepts/overview/working-with-objects/owners-dependents/)
  защищает удаление ресурса, пока он используется. Это аналог принципа,
  не прямой конкурент. Следующий замер: конфликт при фоне из сотен
  собственных операций и восстановление сообщения на мобильном экране.

### Медиа для аватара, поста и шага: потерян ответ о сохранении

- Mini App не отправляет multipart снова после потерянного ответа. Для
  уже сохранённого файла запрашивает ссылку по SHA-256 в пределах десяти
  минут, только от текущего владельца. Нет чтения тела файла из БД,
  повторного списания квоты или продления срока ссылки. Отказ по квоте,
  недопустимый формат или 401 не маскируются восстановлением.
- В тесте подписанного HTTP с PostgreSQL 16: для видео 18 МиБ тело
  повторного запроса — 77 байт JSON (без HTTP-заголовков). Параллельные
  чтения вернули тот же URL и не изменили срок, чужой запрос получил
  404, поломка БД — 503. Тест не отправляет файл в Telegram.
- Это восстановление после **сохранения**. Если оборвалась передача
  самого файла, она ещё не продолжается с места обрыва. Следующая
  проверка: отключение сети во время реального мобильного WebView.
  [tus](https://tus.io/protocols/resumable-upload) — ориентир для
  возобновления передачи, не сравнительный тест продуктов.

### Сценарии: защита от правки устаревшего черновика

- Mini App привязывает добавление, замену, перемещение и удаление шага,
  публикацию и отмену черновика к открытой версии. Сервер сравнивает её
  под тем же замком строки, под которым записывает изменение. При
  несовпадении возвращает 412 и не меняет опубликованные шаги или
  черновик. Маршруты без If-Match оставлены для старых клиентов.
- В Chrome 320/390/1280 редактирование после перестановки не затирает
  соседний шаг. Ввод остаётся открытым, обновление просит подтверждение.
  После обновления вручную выбран именно перемещённый шаг. Ответ старого
  экрана не рисует шаги поверх новой карточки сценария.
- Подписанный HTTP на PostgreSQL: до правки устаревшее изменение первого
  шага вернуло 200 и затёрло перемещённый третий. После правки все шесть
  видов устаревших записей заблокированы, из двенадцати одновременных
  записей по одной версии применена одна. Ссылки между шагами, права и
  рабочая версия сохранены; ни один сценарий не запущен. Схема неизменна.
- [Версия файла для обновления через GitHub](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents)
  показывает аналог принципа, не сравнение лидеров. Следующая проверка:
  сколько действий занимает перенос несохранённого текста в длинном
  сценарии при двух редакторах в реальных Telegram WebView.

### Контакты: безопасный откат к сохранённой версии

- Предпросмотр читает текущую карточку и выбранную версию одним запросом.
  Mini App подтверждает именно увиденное сравнение. Если другая вкладка
  изменила карточку, откат возвращает 412; надо перечитать сравнение.
- Восстановление и запись отмены проходят под одним замком и в одной
  транзакции. Сбой записи отмены не оставляет карточку наполовину
  изменённой. Одновременные авторы истории получают разные номера версий.
  Повтор без изменений не добавляет пустую версию. Миграция не нужна;
  старый клиент без маркера сравнения сохраняет совместимость, но сам
  откат всё равно атомарный.
- На PostgreSQL один и тот же искусственный сбой дал 500 в обеих версиях.
  Раньше карточка при этом изменялась без возможности отмены, теперь
  остаётся прежней. Из 12 подтверждений одного сравнения прошло одно;
  отмена вернула текст, который реально был в карточке. Чужой контакт
  недоступен. Chromium 320/390/1280 показывает новое сравнение до записи.
- [Отмена изменений в Google Contacts](https://support.google.com/contacts/answer/7280886)
  служит ориентиром для восстановления; одинаковые сценарии не измерены.
  Следующая проверка: время и число действий на Android при конфликте
  с одновременно открытой карточкой.

### Журнал операций: страница и счётчики из одного снимка

- Срезы «Ошибки», «События», «Повторы» и «Пропущено» теперь возвращают
  ровно соответствующие строки, включая варианты статусов старых воркеров.
  Поиск одинаково сужает счётчики и выдачу; проценты и подчёркивания
  в названии ищутся буквально. Чужая операция возвращает 404.
- Подписанный локальный HTTP + PostgreSQL: после коммита строки между
  двумя чтениями старый ответ показывал новое событие со старым итогом.
  Теперь оно появляется только в следующем запросе, вместе с новым
  числом. Это гарантия внутри одной страницы; прежний offset между
  отдельными запросами не является снимком всего журнала.
- Отсутствие связи с базой не выглядит пустой операцией: сервер отдаёт
  503, карточка остаётся доступна и журнал можно перечитать. Пустой
  журнал после истечения срока хранения явно отличается от нового.
- При поиске проверка цели и сообщения выполняется один раз; длинные
  данные загружаются только для ограниченной страницы. На 120 000
  записей, 24 локальных HTTP-замера на режим: p95 поиска по ошибкам
  170 → 100 мс, запросов SQL 3 → 1 без подгрузки подписей аккаунтов.
  Воспроизводимый стенд: PostgreSQL, `INFRAGRAM_LOG_BENCH=1`,
  `tests/test_operation_log_snapshot_postgres.py -k benchmark -s`.
- [Журналы GitHub Actions](https://docs.github.com/en/actions/how-tos/monitor-workflows/use-workflow-run-logs)
  служат ориентиром поиска и разбора ошибок. Прямого сравнительного
  замера нет; следующий тест — время поиска причины на реальном WebView.

### Календарь: сохранение только проверенной версии расписания

- Mini App запоминает точную версию выбранного пункта календаря и отправляет
  её с сохранением. Сервер сравнивает эту версию с текущими временем,
  повтором и, у расписания бота, текстом под блокировкой строки PostgreSQL.
  Экраны старых версий без заголовка остаются совместимыми. Поведение
  очереди, отправки и время запуска не изменились.
- На прежнем коде устаревшая форма могла снова включить снятый повтор.
  Из двенадцати конкурентных правок одной рассылки проходили все двенадцать.
  На новом коде повтор остаётся снятым, а из двенадцати правок проходит одна:
  остальные получают 412. Календарь не позволяет изменить чужую запись
  и перестаёт редактировать расписание бота после его удаления.
- Chromium 320/390/1280: при конфликте текст остаётся в открытой форме;
  свежая форма читает серверную версию; запоздавший ответ не закрывает
  уже открытый редактор другого пункта. Реальных запусков в Telegram нет.
- [Редактирование в календаре Buffer](https://support.buffer.com/en-us/articles/how-to-use-buffers-calendar-feature-FSSKbH32DN)
  служит продуктовым ориентиром. Прямого сравнительного замера нет.
  Следующий замер: время восстановления после конфликта на телефоне.

### Гео-сеть: сверка и восстановление связей с экосистемой

- Карточка показывает, какие завершённые результаты есть в выбранной
  экосистеме, а какие остались только в плане. Итог охватывает весь план,
  а не показанную страницу. У целей различаются статусы ссылки и
  доступности в своём каталоге.
- Кнопка восстанавливает связи своих каналов, групп и ботов с явно
  подтверждённой личной экосистемой. Она не создаёт и не меняет ресурс
  в Telegram, не подбирает его по @имени и не ставит задание. Подтверждение
  относится к конкретным ресурсам. Новые права в общей экосистеме не
  добавляются. Отсутствующие, чужие, заблокированные и удалённые записи
  пропускаются и не маскируются под подключённые.
- Подписанный HTTP и PostgreSQL: на плане из 507 целей раньше было
  100 из 502 доступных ресурсов в экосистеме, пути сверки и ремонта
  не было. Теперь одна запись добавила 402 связи, 11 повторов добавили
  ноль. Четыре недоступных результата и одна ожидающая цель не тронуты.
  Замена набора при прежнем числе, либо параллельное открытие общего доступа,
  отменили запись. Искусственный сбой аудита откатил все 402 связи.
  Синтетическая очередь Telegram не изменилась. На этом стенде все
  12 подтверждений завершились примерно за секунду; это не SLA.
- Chromium 320/390/1280: отмена и подтверждение после ухода с карточки
  ничего не пишут, конфликт перечитывает план, успешная повторная
  проверка больше не предлагает запись. Тесты:
  `tests/test_geo_membership_postgres.py`,
  `node deploy/scripts/check_geo_membership_dom.mjs`.
- [Сверка факта с планом в Argo CD](https://argo-cd.readthedocs.io/en/latest/user-guide/auto_sync/)
  служит ориентиром, а не прямым сравнением. Следующий замер на телефоне:
  время от открытия большого плана до восстановления локальных связей.

### Гео-сеть: просмотр большого плана во время исполнения

- Порядок целей определяется географией и ID, а не изменчивым статусом.
  На подписанном HTTP и отдельном PostgreSQL при 100 переходах статуса
  между первой и второй страницами старая версия вернула только 400
  различных целей из 500 (100 дубликатов); новая вернула все 500 без дублей.
- Счётчики, сохранённое назначение, операция, связи и строки страницы теперь
  читаются из одного снимка. В контролируемой гонке прежняя страница
  показала завершённую цель со сводкой, которая её ещё не посчитала. Новая
  согласована, следующее чтение уже видит изменение. Чтение не блокировало
  запись статуса, не запускает и не меняет операции.
- Если между запросами изменился состав отфильтрованной выдачи, Mini App
  загружает её с начала, сохраняет фильтр и не приклеивает страницу к
  старым строкам. Проверено в собранном Mini App при ширине 320/390/1280.
  Ранее загруженные страницы без фильтра сохраняют статусы, которые были
  видны при их чтении, до обновления карточки.
- Воспроизведение: `tests/test_geo_membership_postgres.py` (ветка сравнения
  `GEO_PAGING_BASELINE=1` на базе f99182d4) и
  `node deploy/scripts/check_geo_membership_dom.mjs`.
  [Ориентир Kubernetes](https://kubernetes.io/docs/reference/using-api/api-concepts/#retrieving-large-results-sets-in-chunks)
  фиксирует версию всей выборки; здесь снимок действует на один запрос, а
  смена отфильтрованного состава вызывает обновление. Это не сравнение продуктов.

### Крупное задание Гео-сети: от каталога до исполнителя

- Для новых каналов сохранение из Mini App принимает до 20 000 целей одним
  заданием. Подбор по фильтрам каталога не требует обходить страницы и не
  выдаёт недобор за успешный выбор. Другие типы и смешанный режим не
  расширялись. Один набор настроек, одна запись задания в списке, на экране
  доступны все партии по 50 без повторного ввода. Генерация адресов идёт
  до разбивки; резервные адреса не пересекаются между партиями.
- Все партии и их связи с выбранной экосистемой записываются атомарно. Повтор
  не создаёт копии. Сохранение не отправляет запросы в Telegram. Запуск
  отдельным подтверждением; одновременно принимается не более одной партии
  задания. Карантин, дневной бюджет и паузы аккаунта соблюдаются. Если
  исход создания неизвестен, цель требует сверки, а не повторного создания.
- Перед вызовом исполнителя проверяется именно та попытка, которую взял
  процесс: отмена, пауза, перенос, отозванное подтверждение и изменение
  владельца прогона больше не пропускают устаревшую задачу. Стартовое
  уведомление о создании канала не тормозит исполнитель при медленном ответе
  Telegram: отдельная надёжная очередь доставки использует те же настройки
  владельца. Остальные уведомления и исполнители доставку не меняли.
- Подписанный HTTP и отдельный PostgreSQL: 20 000 целей / 400 партий /
  20 000 различных запланированных @адресов за ~1,6–1,9 с; прежде API
  отвергал запрос на 20 000. Одна принятая партия = 50 целей, не 20 000.
  Два параллельных запуска принимают одну партию, повтор сохраняет её ID.
  Сбой на второй записи откатывает всё. Синтетическая задержка уведомления
  1,2 с: от начала разбора очереди до вызова подменного исполнителя
  ~1,26 с до изменения и ~0,02–0,07 с после. Это не замер ожидания тика,
  времени Telegram или создания 20 000 живых каналов.
- `tests/test_geo_channel_rollout_postgres.py`,
  `tests/test_sharded_executor_postgres.py`,
  `node deploy/scripts/check_geo_channel_rollout_dom.mjs`.
  [Telegram отдельно документирует обязательные серверные паузы](https://core.telegram.org/api/errors).
  Превосходство над конкурентами не измерено.

### Автопродолжение подтверждённой серии приватных каналов

- Режим только для новых приватных каналов до первого запуска задания.
  В настройках серии нет публичных адресов, первых публикаций, приглашений
  и автопродвижения. Это отдельный явно подтверждаемый запуск. Обычный
  ручной запуск партий, в том числе публичных каналов, не изменился.
- Подтверждение связано с точным составом, аккаунтами, оформлением и
  экосистемой партий. Серия помещает в очередь одну партию за раз через
  обычные проверки тарифа, доступа и ограничений. Момент постановки и
  квитанция серии записываются одной транзакцией. Повтор подтверждения,
  параллельный сторож и рестарт не создают новые копии.
- Переход дальше требует успешного статуса и ID для каждой цели предыдущей
  партии, а при заказанном аватаре — его применения. После завершения
  выдерживается не менее минуты. Если результат не подтверждён, тариф
  недоступен или условия изменились, серия останавливается. Кнопка в Mini
  App прекращает запуск следующих партий, не отменяя уже принятую.
- На отдельном PostgreSQL и в собранном Mini App: у задания на 1000
  приватных каналов одна проверка/подтверждение вместо 20. Стендовый
  просмотр 20 000 целей проверил весь состав и поставил только одну
  партию из 50. Синтетическая серия из трёх партий прошла полностью;
  отказ, неизвестный исход, смена поля, остановка и сбой транзакции
  проверены отдельно. Ни одного внешнего запроса Telegram не делали.
- Приёмка: `tests/test_geo_channel_series_postgres.py` и
  `node deploy/scripts/check_geo_channel_rollout_dom.mjs`. Это сокращение
  ручных действий относительно предыдущей версии, не замер времени
  создания живых каналов и не сравнение с конкурентами.

#### Переход между партиями без повторной минуты ожидания

- Следующая партия приватной серии сохраняет точный срок очередной проверки:
  `finished_at + 60 секунд`. Проверка чуть раньше срока больше не начинает
  отсчёт с нуля. Интервал опроса, ограничения Telegram и настройки аккаунта
  не меняются. Предыдущее подтверждение принимается только от приватной
  операции ожидаемой партии, принадлежащей тому же владельцу.
- На отдельном PostgreSQL проверка за 1,5 секунды до срока раньше сдвигала
  дату запуска ещё на 58,5 секунды. После изменения добавочный сдвиг — 0;
  на первом вызове после срока восемь одновременных проверок записали одну
  следующую партию, примерно через 7 мс после срока. Это вызов планировщика
  на стенде, а не время обычного тика или выполнения в Telegram.
- Приёмка: `tests/test_geo_channel_series_postgres.py`; чужой владелец,
  неверный план, иной тип и операция вне приватной серии не разрешают переход.

### Обычная Фабрика: быстрый подхват подтверждённой приватной задачи

- После того как очередь и квитанция записаны, общий процесс API и
  исполнителя может сразу проверить новую задачу на создание до 50
  приватных каналов или чатов с обычным тарифным допуском. Запусков со
  свободной квотой, публичным @, промо, публикациями или отложенным
  временем это не касается. Размер задания и темп Telegram не меняются.
- Дополнительный проход (до одного за обычный круг) берёт только такие
  задачи из начала штатной очереди и только при подтверждённой аренде
  исполнителя. Действуют прежние ограничения на владельца и аккаунт,
  порядок, пауза, тариф, дедуп и проверка попытки перед исполнением.
  Сигнал в памяти не заменяет PostgreSQL: без него, при рестарте или
  раздельных процессах остаётся обычная очередь.
- Подписанный HTTP, живой цикл исполнителя и отдельный PostgreSQL:
  от отправки сразу после штатного опроса до подменного метода Telegram
  около 10,2 с без сигнала и 0,27–0,42 с с сигналом на приватном канале
  и чате. Шесть одновременных повторов приняли одну операцию. Без внешних
  вызовов; это не p95 приложения и не время создания целой партии.
- На очереди в 50 000 записей / 500 владельцев p95 штатного SQL в
  чередующемся тесте из 30 замеров был 42,6 мс до / 40,5 мс после; отдельный
  проход по сигналу 43,5 мс. Улучшение стоимости БД не заявляется.
- Приёмка: `tests/test_factory_dispatch_hint_postgres.py`, очередь при
  нескольких исполнителях, идемпотентная квитанция и защитные проверки.
  [Temporal использует метрику ожидания до старта](https://docs.temporal.io/best-practices/worker);
  сопоставимое измерение с ним не проводилось.

### Обычная Фабрика: выбранные аккаунты не исчезают во время запуска

- Новая подтверждённая задача на создание приватных каналов или чатов
  без публичных адресов, контента и продвижения фиксирует порядок выбранных
  аккаунтов. Повтор сверяет шаги с прежними местами в плане, а не с текущим
  рейтингом аккаунтов. Новое правило не пересчитывает уже начатые старые
  задания. Путь бесплатной квоты, другие модули и действия не менялись.
- Если один аккаунт занят, операция ждёт весь подтверждённый набор по
  обычному расписанию очереди; случайно взятые аренды сразу отпускаются.
  При известной паузе выбранных аккаунтов следующая проверка назначается
  не раньше ближайшего момента, когда доступны все. Недоступный по другой причине
  аккаунт не заменяется другим. При явном снятии владельцем или потере
  сессии во время выполнения не переносятся цели этого аккаунта на соседний.
  Цена полноты партии: свободные аккаунты не стартуют раньше остальных.
- На отдельном PostgreSQL, через подписанное подтверждение Mini App и
  штатную очередь: при занятом втором аккаунте было 2 из 4 с итогом
  «готово»; теперь очередь держит 4 цели, без вызовов Telegram до
  освобождения аккаунта, затем выполняет 4 из 4. Отдельно прошли 50 из 50
  на 25 аккаунтах с 50 разными квитанциями; изменение рейтинга и потеря
  сессии не перемещают шаги. Повтор подтверждения не создаёт вторую
  операцию; чужой аккаунт отклоняется. На стенде ответ Telegram и
  календарные паузы имитировались, поэтому это не замер реальной скорости
  создания и не изменение ограничений Telegram.
- Приёмка: `tests/test_factory_confirmed_roster_postgres.py`.
  [Temporal документирует безопасное возобновление задач](https://docs.temporal.io/activities);
  для сравнения нужен одинаковый сценарий с занятым исполнителем, точным
  набором целей и временем полного завершения. Превосходство не измерено.

### Отмена Гео-сети: один статус в карточке, списке и партиях

- При отмене через очередь план мог оставаться «Работает», даже когда
  связанная операция уже была отменена. Mini App читает актуальное
  подтверждение создания по владельцу, типу и ID плана. Принятая
  текущая работа имеет приоритет над старой отменой; сокращённые итоги
  не выдаются за выполненные. Партия без запуска не перебивает отмену.
- Возврат из отменённой операции обновляет карточку и список планов
  без повторного запуска и без ручного обновления приложения.
- Стенд: очередь реально приняла отмену, строка плана нарочно осталась
  «running». До правки API повторял её, после показывал отмену для
  одиночного плана и партии, сохраняя счётчик уже выполненных целей.
  Чужая и несвязанная операция не влияют на ответ; новый принятый
  запуск и пауза отображаются корректно.
- Приёмка: `tests/test_geo_cancelled_status_postgres.py`,
  `deploy/scripts/check_geo_channel_rollout_dom.mjs`. Это исправление
  отображения, не изменение отмены уже отправленного запроса Telegram.
- На отдельном PostgreSQL, у одного владельца 50 000 записей очереди
  и 419 планов (включая раскладку из 400 партий), страница из 20
  планов: локальный p95 22,1 → 42,9 мс на 30 последовательных чтениях.
  Дополнительная проверка статуса имеет стоимость; ускорение не заявлено.

### Старт приватной Фабрики после освобождения аккаунта

- Для уже подтверждённой приватной партии общий процесс больше не ждёт
  остаток 90-секундной технической отсрочки, если получил событие об
  освобождении всех недостающих аккаунтов. На ближайшем обычном опросе
  очередь сверяет ровно тот срок ожидания, который сама записала. Порядок,
  число рабочих мест, захваты аккаунтов, предел ожидания и темп Telegram
  не меняются. При пропуске события, чужом процессе или рестарте
  остаётся долговечное расписание очереди.
- Не переносим назначенный пользователем срок, отмену, ожидание
  подтверждения, активную аренду или паузу аккаунта. Сигнал не запускает
  операцию сам. До 32 ожидающих партий в памяти; в обычном опросе без
  готовых сигналов нет дополнительных обращений к БД. Сигналы объединены
  в одну проверку, занятые строки пропускаются.
- Стенд: подписанный запрос Mini App, работающий лидер очереди,
  отдельный PostgreSQL и подменный Telegram. Два из трёх аккаунтов
  удерживались; после первого освобождения обращения не было.
  После второго старое расписание запрещало выполнить задачу ещё
  около 89,6 секунды; новый путь дошёл до подменного Telegram примерно
  за 9,6 секунды и выполнил 6 из 6 целей по одному разу. Это не замер
  времени создания в живом Telegram и не изменение его ограничений.
- Приёмка: `tests/test_factory_lease_handoff_postgres.py`.
  [Schedule-to-start в Temporal](https://docs.temporal.io/encyclopedia/detecting-activity-failures)
  даёт ориентир метрики; одинаковый тест полной партии ещё не сравнивали.

### Подхват той же приватной партии между процессами

- Ожидание не требует сигнала того, кто освободил аккаунт. Исполнитель,
  записавший техническую задержку, проверяет не больше 32 точных
  записей за штатный опрос PostgreSQL. Пустой список не трогает базу;
  на занятой строке действует SKIP LOCKED, а задержка на получение
  соединения и запрос ограничена одной секундой. Техническая задержка
  остаётся исходным вариантом после перезапуска или недоступности БД.
- Подписанный запуск Mini App на отдельном PostgreSQL 16: два из трёх
  аккаунтов арендовал реальный второй процесс, с отдельным подключением
  и идентификатором. Первое освобождение не начало работу. Исходная
  версия после второго держала ещё 89,6 с технической отсрочки и не
  дошла до имитации Telegram за 14 с. Новая версия дошла за 9,59 с,
  создала 6 из 6 целей на стенде ровно по одному разу. Не изменение
  пропускной способности Telegram.
- Без отмены прав владельца, резервов аккаунтов или срока Telegram:
  сравнивается точный записанный дедлайн, задержка не меняется для
  переноса, отмены, остановленных аккаунтов, другого владельца,
  ожидания подтверждения и активной паузы. Штатный захват и темп
  не меняются. В разделённом режиме немедленный запуск не включён.
- Замер стоимости: 50 000 синтетических аккаунтов, 32 ожидающие партии
  по 24 аккаунта, 30 замеров после разогрева: p95 дополнительной
  проверки 10,4 мс. Сопоставимый внешний замер не проводился.
  [Celery ETA](https://docs.celeryq.dev/en/stable/userguide/calling.html#eta-and-countdown)
  служит ориентиром для задержки старта. Следующий критерий: восстановление
  ожидания после перезапуска исполнителя и p95 при конкурентной очереди.

### Потерянное подтверждение запуска проекта (пилот)

- Прежний Mini App при потере ответа POST искал только текущий активный запуск
  проекта. Уже отменённый/завершённый запуск не находился, а при другом текущем
  запуске связь с отправленным запросом не была доказана. После привязки узла
  повтор старого POST отклоняется новой топологией (409), после отключения
  прежнего исполнителя — 404.
- После потери ответа подписанный запрос на чтение квитанции восстанавливает ID
  именно принятой операции; результат открывается сразу, включая отмену. Не
  повторяет постановку, не считает отсутствие квитанции отказом и не отмечает
  завершённую операцию как активную. Подтверждение привязано к владельцу,
  проекту и исполнителю и действует в прежнем десятиминутном окне.
- PostgreSQL 16 + подписанный HTTP, Telegram заменён имитацией: 5 серий по 24
  параллельных чтения, p95 44,38 мс с 50 000 старыми записями того же владельца;
  все 120 получили точный ID, ноль новых заданий. Обычный удачный POST остаётся
  без дополнительных запросов. Запустить замер:
  `INFRAGRAM_BENCH_PROJECT_RECEIPT=1 pytest -s tests/test_project_deployment_postgres.py`
  на изолированной схеме с `INFRAGRAM_TEST_DSN`.
- Production lazy build: `node deploy/scripts/check_project_deploy_receipt.mjs`
  под 320/390/1280 в светлой и тёмной темах открывает исходную отменённую
  операцию после одного оборванного POST. Следующая проверка: обрыв до фиксации
  записи и перезапуск Mini App (сейчас квитанция привязана к открытому экрану).

#### Квитанция после закрытия Mini App

- До отправки подтверждённого запуска Mini App сохраняет локально до 10 минут
  только отпечаток квитанции и номер проекта, не разрешение на запуск, не имя
  и не реквизиты исполнителя. Отпечаток не принимается ручкой постановки.
- Открыв тот же проект, можно проверить предыдущий запуск и перейти к
  точному ID. Если записи пока нет, кнопка остаётся доступной. Проверка не
  запускает новое задание. Сервер проверяет владельца проекта и текущий
  доступ к пилоту, читает только совпавшую запись за последний час.
- PostgreSQL 16, 50 000 старых запусков, 5 серий по 24 одновременных
  чтения, половина по отпечатку, p95 43,5 мс, все 120 вернули исходный
  ID. Посторонний пользователь, другой проект и поддельный отпечаток
  не получают квитанцию; новые операции не появляются.
- `PROJECT_REOPEN=1 node deploy/scripts/check_project_deploy_receipt.mjs`:
  закрытие страницы до HTTP-ответа, новый документ в том же профиле,
  сначала квитанции нет, затем открывается именно отменённый исходный запуск.
  320/390/1280 px, обе темы; прежняя сборка не сохраняла квитанцию.
  В другом профиле или после очистки данных устройства остаётся журнал проекта.

### Перезапуск исполнителя во время технической задержки приватной Фабрики

- До исправления новый процесс не знал, какой срок записал предыдущий
  исполнитель. На отдельном PostgreSQL после второго освобождения
  аккаунта оставалось 86,51 с отсрочки; партия из шести целей завершилась
  за 91,28 с. После исправления новый процесс на том же сценарии
  завершил 6 из 6 целей без дублей примерно за 10 с. Telegram подменён,
  срок захвата лидерства не входит в замер: тест имитирует истёкшую
  аренду старого процесса, не переписывая срок самой операции.
- После подтверждённого возврата в очередь исполнитель сохраняет
  отдельную техническую отметку с точным сроком. При старте читает
  не больше 32 ближайших отметок; дальнейший штатный проход сверяет
  владельца, тип, статус, тот же срок и доступность всего набора
  аккаунтов. Без отметки или при сбое базы действует старая отсрочка.
  Отмена и пользовательское расписание сохраняются. Число рабочих
  мест, захват аккаунтов и ограничения Telegram не изменились.
- Проверка: `tests/test_factory_lease_handoff_postgres.py`. Отдельный
  сценарий покрывает перенос, отмену, расписание без технической
  отметки, замену истёкшей отметки и предельный объём чтения на старте.
  Один стартовый запрос: 32 из 80 свежих отметок при 20 000 истёкших,
  p95 0,72 мс по 30 последовательным прогонам на стенде.
  [Temporal](https://docs.temporal.io/encyclopedia/detecting-activity-failures#schedule-to-start-timeout)
  использует отдельную метрику ожидания исполнения; сопоставимая
  проверка на том же сценарии не проводилась.

### Готовая партия за занятыми после перезапуска

- Переполнение списка в памяти больше не мешает записать точный срок в
  PostgreSQL. Если ждёт больше 32 партий, после старта исполнитель
  проверяет по 128 сохранённых отметок за штатный проход, с переходом
  к следующей странице и возвратом к началу. За один проход он переводит
  в обычную очередь не больше 32 готовых партий. Без переполнения
  дополнительного просмотра таблицы нет, без работы нет запроса.
- Реальный новый процесс, отдельный PostgreSQL, подменный Telegram:
  одна готовая партия стояла за 64 партиями с замороженным аккаунтом.
  Исходная версия не завершила её за 15 секунд после последнего
  освобождения. Новая завершила 6 из 6 за 9,72 с, без дублей. Остальные 64
  задания сохранили свои сроки.
- Отдельный тест поставил готовую партию за 128 занятыми отметками:
  два исполнителя добираются до неё следующим проходом, а точное
  расписание после подхвата не меняется повторно. Перенос владельца,
  отмена и несоответствие владельца не дают подхватить заявку.
  Исполнение всё равно забирает штатная очередь, лимиты и права не
  менялись. Ориентир механизма конкуренции: [PostgreSQL SKIP LOCKED](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE).

### Допуск к следующему действию при развёртывании проекта

- Проверка отмены в начале цикла могла ещё помнить «выполняется»,
  пока другой процесс уже зафиксировал отмену или забрал операцию.
  На PostgreSQL в обоих сценариях старая версия дошла до одного
  подменного вызова создания ресурса. Теперь перед шагом сверяется
  точный захват операции: владелец, процесс, время старта попытки
  и допустимый статус. Для нового канала запись намерения стоит
  в той же транзакции, под короткой блокировкой строки операции.
- Подписанная отмена владельца, смена процесса, новый захват тем
  же процессом и поставленная во время подготовки пауза: 0 вызовов,
  новая попытка и узел не изменены. Разрешённая попытка сделала
  ровно 1 вызов и записала полученный ID. Отмена перед связью
  администратора также не дошла до транспорта. Просроченный
  исполнитель не публикует итог вместо актуального. Уже допущенный запрос к
  Telegram не откатывается; его результат по-прежнему нужно сверять.
- Проверка допущенного шага: PostgreSQL, 30 последовательных проб,
  p95 0,45–0,47 мс без транспортного запроса. Вызовы Telegram в тестах
  заменены имитацией. Регрессия: `tests/test_project_execution_stop_postgres.py`.
  Для сопоставления с [отменой Activity в Temporal](https://docs.temporal.io/encyclopedia/detecting-activity-failures#activity-heartbeats)
  потребовался бы одинаковый тест задержки отмены во время исполнения.

### Поздний ответ при передаче развёртывания проекта

- После ухода запроса подтверждённый результат узла и итог попытки —
  разные записи. Новый исполнитель может получить задачу, пока прежний
  ещё ждёт ответ. Старая версия перезаписала результат новой попытки
  в 3 из 3 сценариев: поздний ответ с ID, отсутствие ответа и смена
  попытки непосредственно в момент сохранения итога.
- Теперь прогресс и итог привязаны к владельцу, процессу и времени
  захвата. Перед обработкой результата проверяется текущая попытка,
  а при записи применяется тот же предикат в UPDATE. Опоздавший
  исполнитель не закрывает новую попытку и не меняет её результат.
  Уже полученный ID всё равно сохраняется в узле; если ответа нет,
  остаётся отметка «Требуется сверка», без автоматического создания
  того же объекта повторно.
- PostgreSQL и имитация Telegram: 0 из 3 записей результата затёрты,
  вызов создания в каждом сценарии ровно один. После потери ответа
  повторный вход нового исполнителя не вызывает Telegram повторно.
  Отмена во время вызова осталась отменой; текущая попытка без ответа
  получила ошибку сверки. Проверка: `tests/test_project_late_result_postgres.py`.
  [Temporal](https://docs.temporal.io/activities) рекомендует
  идемпотентные шаги при повторах; одинаковый стенд не сравнивался.

### Повтор записи в каталог после подтверждённого создания ресурса

- У подтверждённого развёртывания Telegram ответил с ID, но запись в
  каталог отклонялась. На PostgreSQL старая версия оставила узел без ID
  и завершила операцию ошибкой: повтор записи не был запланирован.
- Теперь сначала сохраняется закрытое подтверждение под тем же
  владельцем, проектом, узлом, аккаунтом и операцией. Если каталог не
  записался, штатная очередь через 10 секунд повторяет **только** локальную
  запись, не создание. Привязка узла, каталог, прогресс и удаление
  подтверждения фиксируются одной транзакцией. Свежие данные каталога
  не перезаписываются. Неподтверждённый ответ по-прежнему требует сверки.
- В тесте настоящий поллер PostgreSQL привязал ресурс после снятия
  отказа каталога: 0 → 1 подтверждённая привязка, один подменный вызов
  Telegram. Два узла сохранили 2 из 2 шагов, если первый уже был записан.
  Остальные шаги не запускаются, при них итог частичный. Отмена,
  переименование узла и чужой владелец/аккаунт/операция блокируют
  подхват. При повторном отказе видна необходимость сверки.
- Граница: если база не приняла и само подтверждение, автоматической
  привязки нет. Тест `tests/test_project_receipt_recovery_postgres.py`.
  [Temporal](https://docs.temporal.io/activities) рекомендует
  идемпотентный повтор; сопоставимого замера не проводили.
