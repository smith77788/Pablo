"""S6: экран на пустой и на заполненной базе — понятный текст.

Сценарий владельца по модулям S6: «Аккаунты», «Здоровье», «Операции», карточки
аккаунта и операции, «Прокси», «Прогрев», «Боты», «Каналы», главная и
командный центр. На пустой базе — объяснение и следующий шаг, а
не пустота и не «Ошибка»; на заполненной — свои данные, без «undefined»,
«NaN», «[object Object]», без блока ошибки, без ответа 5xx и ошибок JS.

У владельца с данными есть живой и мёртвый прокси, два бота и канал, и
экраны обязаны показать именно их. На экране операций раскрывается блок
«Сбои операций» за сутки и за неделю: у пустого — «Сбоев нет», у владельца с
данными — упавшая рассылка и частичный инвайт.

В отличие от DOM-проверок на заглушках, ответы здесь настоящие: тест поднимает
сервер мини-аппа на мигрированной базе, заводит двух владельцев (пустого и с
аккаунтами и операциями) и гоняет экран в Chromium против него
(deploy/scripts/check_s6_screens_dom.mjs). Данные синтетические, Telegram нет.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)

SECRET = "123456789:synthetic-s6-screens-only"
EMPTY_OWNER = 990_006_001
FILLED_OWNER = 990_006_002
ROOT = Path(__file__).resolve().parents[1]


async def _seed(pool) -> dict:
    from database.repos.accounts import upsert_tg_account

    accs = []
    for i, name in enumerate(("Анна Проверка", "Борис Проверка")):
        acc_id, created, _ = await upsert_tg_account(
            pool, FILLED_OWNER, f"+7000600000{i}", f"1BVtsS6-synthetic-session-{i}",
            990_600 + i, name, f"s6_acc_{i}")
        assert created
        accs.append(acc_id)
    ops = {}
    for op_type, status, label, total, done, err in (
            ("mass_invite", "partial", "Приглашение в чат S6", 5, 3, None),
            ("run_broadcast", "failed", "Рассылка S6", 4, 0, "FloodWait 3600"),
            ("parse_audience", "done", "Сбор аудитории S6", 10, 10, None)):
        ops[op_type] = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id, op_type, status, params, label, total_items, "
            "done_items, last_error, error_msg, result, started_at, finished_at) "
            "VALUES($1,$2,$3,'{}'::jsonb,$4,$5,$6,$7,$7,$8::jsonb, now()-interval '5 minutes', now()) "
            "RETURNING id",
            FILLED_OWNER, op_type, status, label, total, done, err,
            json.dumps({"ok": done, "total": total, "failed": total - done, "status": status}))
    log = [(ops["mass_invite"], 1, "@s6_person_1", "ok", "приглашён"),
           (ops["mass_invite"], 2, "@s6_person_2", "error", "not added (privacy/limit — missing_invitee)"),
           (ops["run_broadcast"], 1, "@s6_chat", "error", "FloodWait 3600")]
    for op_id, step, target, status, message in log:
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
            "VALUES($1,$2,$3,$4,$5,$6)", op_id, step, target, status, message, accs[0])
    # Модули 3, 5, 6: живой и мёртвый прокси, два бота, канал.
    from database import db
    from services.token_vault import encrypt_token, proxy_fingerprint
    for label, host, alive in (("Прокси S6 живой", "203.0.113.10", True),
                               ("Прокси S6 мёртвый", "203.0.113.20", False)):
        url = f"socks5://s6user:s6pass@{host}:1080"
        await pool.execute(
            "INSERT INTO user_proxies(owner_id, label, proxy_url, proxy_type, proxy_fp, is_alive, "
            "last_check) VALUES($1,$2,$3,'socks5',$4,$5, now())",
            FILLED_OWNER, label, encrypt_token(url), proxy_fingerprint(url), alive)
    for i, (uname, name) in enumerate((("s6_first_bot", "Бот Первый S6"),
                                       ("s6_second_bot", "Бот Второй S6"))):
        added = await db.add_bot(pool, f"{990_700 + i}:synthetic-s6-token-never-used",
                                 990_700 + i, uname, name, FILLED_OWNER)
        assert added is True, added
    await pool.execute(
        "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username, type, "
        "members_count, is_admin, is_creator) VALUES($1,$2,$3,'Канал S6','s6_channel','channel',"
        "42,TRUE,TRUE)", FILLED_OWNER, accs[0], 990_800)
    return {"account_id": accs[0], "op_id": ops["run_broadcast"]}


@pytest.mark.asyncio
async def test_module_screens_explain_themselves_on_empty_and_filled_base(migrated_local_dsn, monkeypatch):
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    from services import mini_app_api
    from services.mini_app_auth import make_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    pool = await asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=8)
    app = web.Application()
    mini_app_api.setup_routes(app, pool)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        seeded = await _seed(pool)
        owners = [
            {"name": "пустой", "uid": EMPTY_OWNER, "token": make_token(EMPTY_OWNER, SECRET),
             "expect": {"opshealth1": ["Сбоев нет"], "opshealth7": ["Сбоев нет"]}},
            {"name": "с данными", "uid": FILLED_OWNER, "token": make_token(FILLED_OWNER, SECRET),
             "account_id": seeded["account_id"], "op_id": seeded["op_id"],
             "expect": {"accounts": ["Анна Проверка", "Борис Проверка"],
                        "ops": ["Рассылка S6"],
                        "accdetail": ["Анна Проверка"],
                        "proxies": ["Прокси S6 живой", "Прокси S6 мёртвый", "Не отвечает"],
                        "bots": ["Бот Первый S6", "Бот Второй S6"],
                        "channels": ["Канал S6"],
                        "opshealth1": ["упало 1", "частично 1", "Рассылка по аудитории"],
                        "opshealth7": ["упало 1", "частично 1", "Рассылка по аудитории"]}},
        ]
        proc = await asyncio.create_subprocess_exec(
            "node", "deploy/scripts/check_s6_screens_dom.mjs", cwd=str(ROOT),
            env={**os.environ, "PYTHON": sys.executable,
                 "S6_API_BASE": f"http://127.0.0.1:{server.port}",
                 "S6_OWNERS": json.dumps(owners, ensure_ascii=False)},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=240)
        assert proc.returncode == 0, out.decode("utf-8", "replace")
    finally:
        await server.close()
        await pool.close()
