"""Общий темп флота в Postgres: исходы операций и обучаемое состояние аккаунтов.

ЗАЧЕМ. Темп флота (`pacing_engine`: множитель задержки по последним исходам)
и выученная осторожность по аккаунту (`flood_engine`: серия флудов, риск,
паузы по типам действий) жили только в памяти исполнителя. Отсюда две беды:

* **рестарт** — а это каждый деплой — обнулял осторожность: первые действия
  после выпуска шли базовым темпом по флоту, который минуту назад ловил
  флуды;
* **второй процесс** считал темп по своим исходам: флуды, пойманные соседом,
  его не замедляли, и суммарный темп по флоту рос в N раз.

КАК. Цикл раз в `_SYNC_INTERVAL_S`:

1. пишет накопленные исходы в `fleet_pacing_events` и изменённые состояния
   аккаунтов в `account_pacing_state`;
2. читает последнее окно исходов ВСЕХ процессов и отдаёт его движку темпа.

Горячий путь (`recommended_delay`, `get_multiplier`) остаётся синхронным и
читает память: база в нём не участвует, поэтому её недоступность замедляет
только обмен, а не операции. Свои исходы, ещё не записанные в базу, движок
учитывает сразу (см. `PacingEngine._window`).

Состояние аккаунта читается из базы при старте каждой операции
(`flood_engine.hydrate_states`, не чаще раза в минуту на аккаунт) — аккаунт
одновременно ведёт только одна операция (аренда аккаунта в БД), поэтому
свежим оно должно быть именно в момент передачи.

Пауза аккаунта (`tg_accounts.cooldown_until`) сюда не входит: она пишется в
базу сразу, в момент флуда.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from services.logger import log_exc_swallow

log = logging.getLogger(__name__)

_SYNC_INTERVAL_S = 5.0


# Сколько обмен может не проходить подряд, прежде чем это тревога владельцу.
# Одиночный сбой ничего не теряет: исходы и состояния возвращаются в очередь и
# уходят следующим кругом через 5 секунд. Тревожно другое — когда база не
# отвечает так долго, что накопленное может не дожить до неё (рестарт процесса).
# Раньше тревога «обмен темпом флота с базой не удался» приходила на каждый
# блип и пугала владельца потерей, которой не было.
_STALL_ALERT_S = 60.0

# Состояние эпизода сбоев: когда (monotonic) обмен перестал проходить, и
# сообщили ли уже об этом эпизоде.
_failing_since: "float | None" = None
_stall_reported = False
_cycle_failed = False


def _metric(name: str, value: float = 1.0) -> None:
    global _cycle_failed
    if name == "infragram_pacing_sync_errors_total":
        _cycle_failed = True
    try:
        from services import metrics as _m

        _m.inc(name, None, float(value))
    except Exception:
        pass


def _close_cycle(now: float) -> None:
    """Подвести итог круга обмена: эпизод сбоев начался, длится или кончился.

    Счётчик `infragram_pacing_sync_stalled_total` растёт ОДИН раз на эпизод,
    когда обмен не проходит дольше `_STALL_ALERT_S` подряд, — именно он идёт в
    тревогу владельцу. Сырые `..._sync_errors_total` остаются для графика.
    """
    global _failing_since, _stall_reported, _cycle_failed
    failed, _cycle_failed = _cycle_failed, False
    if not failed:
        if _failing_since is not None and _stall_reported:
            log.warning("pacing_store: обмен темпом с базой восстановился")
        _failing_since, _stall_reported = None, False
        return
    if _failing_since is None:
        _failing_since = now
        return
    if not _stall_reported and now - _failing_since >= _STALL_ALERT_S:
        _stall_reported = True
        log.error("pacing_store: обмен темпом с базой не проходит %.0f с подряд",
                  now - _failing_since)
        try:
            from services import metrics as _m

            _m.inc("infragram_pacing_sync_stalled_total", None, 1.0)
        except Exception:
            pass


async def flush_events(pool, worker_id: str = "") -> int:
    """Записать накопленные исходы движка темпа. Сбой — вернуть в очередь."""
    from services.pacing_engine import get_pacing_engine

    eng = get_pacing_engine()
    recs = eng.drain_pending()
    if not recs:
        return 0
    try:
        await pool.execute(
            """INSERT INTO fleet_pacing_events
                   (created_at, action_type, ok, flood, ban, worker_id)
               SELECT to_timestamp(t.ts), t.typ, t.ok, t.fl, t.bn, $6
                 FROM unnest($1::float8[], $2::text[], $3::bool[], $4::bool[],
                             $5::bool[]) AS t(ts, typ, ok, fl, bn)""",
            [float(r["ts"]) for r in recs],
            [str(r.get("type") or "") for r in recs],
            [bool(r.get("ok")) for r in recs],
            [bool(r.get("flood")) for r in recs],
            [bool(r.get("ban")) for r in recs],
            worker_id or None,
        )
        return len(recs)
    except asyncio.CancelledError:
        eng.requeue(recs)
        raise
    except Exception:
        eng.requeue(recs)
        _metric("infragram_pacing_sync_errors_total")
        log_exc_swallow(log, "pacing_store.flush_events")
        return 0


async def pull_window(pool) -> int:
    """Прочитать общее окно исходов (всех процессов) и отдать движку темпа.

    Только за последние 6 часов: хвост таблицы живёт двое суток
    (db_maintenance), и без отсечки флот, простоявший ночь, начинал утро
    с темпом вчерашнего шторма. Состояние отдельных аккаунтов (их флуды,
    паузы, выученные задержки) хранится отдельно — account_pacing_state."""
    from services.pacing_engine import SHARED_WINDOW, get_pacing_engine

    try:
        rows = await pool.fetch(
            """SELECT EXTRACT(EPOCH FROM created_at) AS ts, action_type, ok, flood, ban
                 FROM fleet_pacing_events
                WHERE created_at > now() - INTERVAL '6 hours'
                ORDER BY created_at DESC, id DESC
                LIMIT $1""",
            SHARED_WINDOW)
    except asyncio.CancelledError:
        raise
    except Exception:
        _metric("infragram_pacing_sync_errors_total")
        log_exc_swallow(log, "pacing_store.pull_window")
        return -1
    recs = [{"ts": float(r["ts"]), "type": r["action_type"] or "", "ok": bool(r["ok"]),
             "flood": bool(r["flood"]), "ban": bool(r["ban"])}
            for r in reversed(rows)]
    get_pacing_engine().set_shared(recs)
    return len(recs)


async def flush_account_states(pool) -> int:
    """Записать изменённые состояния аккаунтов. Сбой — вернуть отметки."""
    from services import flood_engine

    states = flood_engine.drain_dirty_states()
    if not states:
        return 0
    try:
        await pool.execute(
            """INSERT INTO account_pacing_state
                   (account_id, consecutive_floods, risk_score, action_delays,
                    last_flood_at, updated_at)
               SELECT t.aid, t.cf, t.rs, t.ad::jsonb,
                      CASE WHEN t.ago IS NULL THEN NULL
                           ELSE NOW() - make_interval(secs => t.ago) END,
                      NOW()
                 FROM unnest($1::bigint[], $2::int[], $3::real[], $4::text[],
                             $5::float8[]) AS t(aid, cf, rs, ad, ago)
               ON CONFLICT (account_id) DO UPDATE SET
                   consecutive_floods = EXCLUDED.consecutive_floods,
                   risk_score = EXCLUDED.risk_score,
                   action_delays = EXCLUDED.action_delays,
                   -- время флуда только вперёд: процесс, не видевший
                   -- свежего флуда соседа, не должен его «состарить»
                   last_flood_at = GREATEST(account_pacing_state.last_flood_at,
                                            EXCLUDED.last_flood_at),
                   updated_at = NOW()""",
            [s["account_id"] for s in states],
            [s["consecutive_floods"] for s in states],
            [s["risk_score"] for s in states],
            [json.dumps(s["action_delays"]) for s in states],
            [s["flood_ago_s"] for s in states],
        )
        return len(states)
    except asyncio.CancelledError:
        flood_engine.requeue_dirty([s["account_id"] for s in states])
        raise
    except Exception:
        flood_engine.requeue_dirty([s["account_id"] for s in states])
        _metric("infragram_pacing_sync_errors_total")
        log_exc_swallow(log, "pacing_store.flush_account_states")
        return 0


async def flush_flood_floor(pool) -> int:
    """Дописать в базу паузы, которые увидела сама дверь к Telegram.

    Порог (flood_engine.note_floor) живёт в памяти: у клиента аккаунта нет
    пула. Здесь пауза ложится в tg_accounts тем же apply_cooldown, что и у
    вызывающих, — он паузу только продлевает, поэтому запись вызывающего и
    эта друг другу не мешают, а счётчик флудов дважды не растёт."""
    from services import flood_engine

    items = flood_engine.drain_floor_unsaved()
    done = 0
    for i, (aid, left) in enumerate(items):
        try:
            ok = await flood_engine.apply_cooldown(
                pool, aid, left, reason="пауза Telegram (замечена на входе)")
        except asyncio.CancelledError:
            flood_engine.requeue_floor_unsaved(items[i:])
            raise
        except Exception:
            ok = False
        if ok:
            done += 1
        else:
            flood_engine.requeue_floor_unsaved([(aid, left)])
            _metric("infragram_pacing_sync_errors_total")
    return done


async def flush_direct_actions(pool) -> int:
    """Дописать в суточный бюджет действия, сделанные мимо очереди операций.

    Их считает дверь к Telegram (account_gate.note_direct_action): кнопка
    бота, мини-приложение и фоновые циклы работают с аккаунтом напрямую и в
    operation_audit не пишут, поэтому очередь считала такой аккаунт свежим и
    добирала ему полный дневной лимит поверх уже сделанного."""
    from services import account_budget, account_gate, account_manager

    items = account_gate.drain_direct_actions()
    done = 0
    for i, (aid, action, n) in enumerate(items):
        owner = (account_manager._ACC_TRANSPORT.get(aid) or {}).get("owner_id")
        if not owner:
            # Владельца ещё нет в карте (аккаунт только добавлен) — подождём
            # следующего перечитывания, действие не теряем.
            account_gate.requeue_direct_actions([(aid, action, n)])
            continue
        try:
            await account_budget.record_actions(pool, int(owner), aid, action, n,
                                                result="ok")
            done += 1
        except asyncio.CancelledError:
            account_gate.requeue_direct_actions(items[i:])
            raise
    return done


async def flush_peer_floods(pool) -> int:
    """Дописать в базу спам-блок, который увидела сама дверь к Telegram
    (account_gate.note_peer_flood): статус и пауза на 48 часов, как у
    исполнителей операций. Уже помеченный аккаунт не трогаем — причину и
    срок там поставил тот, кто знал больше."""
    from services import account_gate, account_status, flood_engine

    items = account_gate.drain_peer_floods()
    done = 0
    for i, (aid, name) in enumerate(items):
        try:
            await pool.execute(
                """UPDATE tg_accounts
                      SET acc_status = 'spamblock', status_reason = $2
                    WHERE id = $1
                      AND COALESCE(acc_status, 'active') NOT IN ("""
                + account_status.sql_dead_list() + ")",
                aid, f"Telegram ответил PEER_FLOOD на {name or 'запрос'} "
                     "(замечено на входе); исходящие действия на паузе 48 ч")
            # Без reason: причину статуса выше (или более раннюю, у уже
            # помеченного аккаунта) пауза затирать не должна.
            if await flood_engine.apply_cooldown(
                    pool, aid, account_gate.PEER_FLOOD_COOLDOWN_S):
                done += 1
            else:
                account_gate.requeue_peer_floods([(aid, name)])
        except asyncio.CancelledError:
            account_gate.requeue_peer_floods(items[i:])
            raise
        except Exception:
            account_gate.requeue_peer_floods([(aid, name)])
            _metric("infragram_pacing_sync_errors_total")
    return done


async def flush_bans(pool) -> int:
    """Выключить в базе аккаунт, про который Telegram ответил «заблокирован»
    на пути мимо очереди (account_gate.note_ban). Запись та же, что у
    исполнителей операций; уже выключенный аккаунт не трогаем."""
    from services import account_gate

    items = account_gate.drain_bans()
    done = 0
    for i, (aid, name) in enumerate(items):
        try:
            await pool.execute(
                """UPDATE tg_accounts
                      SET is_active = FALSE, acc_status = 'banned',
                          status_reason = $2
                    WHERE id = $1 AND is_active = TRUE""",
                aid, f"Telegram: аккаунт заблокирован ({name or 'ответ на запрос'}, "
                     "замечено на входе)")
            done += 1
        except asyncio.CancelledError:
            account_gate.requeue_bans(items[i:])
            raise
        except Exception:
            account_gate.requeue_bans([(aid, name)])
            _metric("infragram_pacing_sync_errors_total")
    return done


async def flush_pace_guard(pool, worker_id: str = "") -> int:
    """Окна предохранителя темпа (services/pace_guard): свои действия в базу,
    чужие — из базы, политики владельцев — в память двери."""
    from services import pace_guard

    try:
        return await pace_guard.sync(pool, worker_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        _metric("infragram_pacing_sync_errors_total")
        log_exc_swallow(log, "pacing_store.flush_pace_guard")
        return 0


async def sync_once(pool, worker_id: str = "") -> None:
    """Один обмен: сначала запись (чтобы окно включало свои исходы), потом чтение."""
    global _cycle_failed
    _cycle_failed = False
    try:
        await flush_events(pool, worker_id)
        await flush_account_states(pool)
        await flush_flood_floor(pool)
        await flush_direct_actions(pool)
        await flush_peer_floods(pool)
        await flush_bans(pool)
        await flush_pace_guard(pool, worker_id)
        await pull_window(pool)
    except asyncio.CancelledError:
        raise
    except Exception:
        # flush_direct_actions пропускает сбой записи бюджета наружу — для
        # эпизода это такой же сбой обмена.
        _cycle_failed = True
        _close_cycle(time.monotonic())
        raise
    _close_cycle(time.monotonic())


async def run_sync_loop(pool, worker_id: str = "") -> None:
    """Фоновый цикл обмена. На остановке — последняя запись, чтобы деплой не
    терял исходы и состояние, накопленные за последние секунды."""
    log.info("pacing_store: обмен темпом с базой запущен (раз в %.0f с)",
             _SYNC_INTERVAL_S)
    await sync_once(pool, worker_id)
    while True:
        try:
            await asyncio.sleep(_SYNC_INTERVAL_S)
            await sync_once(pool, worker_id)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(_final_flush(pool, worker_id))
            except BaseException:
                pass
            raise
        except Exception:
            log_exc_swallow(log, "pacing_store.run_sync_loop")


async def _final_flush(pool, worker_id: str) -> None:
    await flush_events(pool, worker_id)
    await flush_account_states(pool)
    await flush_flood_floor(pool)
    await flush_direct_actions(pool)
    await flush_peer_floods(pool)
    await flush_bans(pool)
    await flush_pace_guard(pool, worker_id)
