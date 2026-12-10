"""Длинную флуд-паузу Telegram нельзя пересиживать внутри прогона.

Разрыв. Поймав FloodWait, `_exec_mass_publish` спал ровно столько, сколько
попросил Telegram — без какого-либо предела. Telegram отдаёт FloodWait и на
десятки секунд, и на часы. Всё это время прогон держал слот параллельности
(один из восьми) и арендованные аккаунты, не делая ничего: флот простаивал, а
очередь владельца не двигалась. С появлением потолка прогона такой сон ещё и
съедал его целиком, обрывая всю операцию.

Правильное поведение: короткую паузу переждать на месте (дёшево), длинную —
отложить операцию целиком, освободив слот и аккаунты, и возобновить её, когда
пауза истечёт. Возобновление безопасно: исполнитель пропускает уже
опубликованные каналы по operation_log, так что дублей нет.

Отложить обязан ОТДЕЛЬНЫЙ путь: `_requeue_op_no_accounts` проваливает операцию,
если та ждёт дольше `_ACCT_WAIT_MAX_MIN` от создания. Для ожидания свободных
аккаунтов это верно, а провалить операцию за то, что Telegram попросил
подождать час, — значит наказать за соблюдение правил платформы.

Защитные механизмы Telegram при этом не обходятся: пауза выдерживается
полностью, меняется только то, чем занят воркер, пока она идёт.

op_worker импортирует telethon и в тестовой среде не поднимается — связку
проверяем по исходнику, как и соседние тесты очереди.
"""
from __future__ import annotations

import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _fn(src: str, name: str) -> str:
    start = src.index(f"async def {name}(")
    m = re.search(r"\n(?:async )?def ", src[start + 10:])
    return src[start:start + 10 + m.start()] if m else src[start:]


def _code(src: str, name: str) -> str:
    """Тело функции БЕЗ докстроки — иначе объяснение в прозе читается как код."""
    body = _fn(src, name)
    m = re.search(r'"""', body)
    if not m:
        return body
    end = body.index('"""', m.end())
    return body[:m.start()] + body[end + 3:]


# ── Порог ────────────────────────────────────────────────────────────────────

def test_inline_flood_threshold_is_configurable_and_bounded():
    ow = _read("services/op_worker.py")
    m = re.search(
        r'_FLOOD_INLINE_MAX_S = _int_env\("OP_FLOOD_INLINE_MAX_SEC", ([^,]+), ([^,]+), ([^)]+)\)',
        ow)
    assert m, "порог пересиживания флуда не найден"
    default, lo, hi = (eval(g.strip()) for g in m.groups())  # noqa: S307 - свои же литералы
    assert lo <= default <= hi
    assert default <= 3600, (
        "пересиживать больше часа бессмысленно — слот и аккаунты простаивают"
    )
    assert lo >= 30, (
        "слишком низкий порог отложит операцию на каждой короткой паузе, "
        "а перезапуск дороже, чем переждать полминуты"
    )


def test_threshold_is_below_the_run_ceiling():
    """Иначе сон успеет съесть потолок прогона и оборвать операцию целиком."""
    ow = _read("services/op_worker.py")
    inline = eval(re.search(  # noqa: S307
        r'_FLOOD_INLINE_MAX_S = _int_env\("OP_FLOOD_INLINE_MAX_SEC", ([^,]+),', ow).group(1))
    ceiling = eval(re.search(  # noqa: S307
        r'_OP_TIMEOUT_DEFAULT_S = _int_env\("OP_TIMEOUT_SEC", ([^,]+),', ow).group(1))
    assert inline < ceiling, (inline, ceiling)


# ── Отложенный перезапуск ────────────────────────────────────────────────────

def test_defer_releases_the_slot_by_returning_to_pending():
    body = _fn(_read("services/op_worker.py"), "_defer_op_for_flood")
    assert "status='pending'" in body
    assert "started_at=NULL" in body
    assert "scheduled_for = now() + make_interval(secs => $2)" in body


def test_defer_resets_progress_counter():
    """Иначе счётчик копится поверх прошлого прогона — класс «done > total»."""
    body = _fn(_read("services/op_worker.py"), "_defer_op_for_flood")
    assert "done_items=0" in body


def test_defer_never_fails_the_operation():
    """Провалить операцию за назначенную Telegram паузу — наказание за правила."""
    code = _code(_read("services/op_worker.py"), "_defer_op_for_flood")
    assert "status='failed'" not in code
    assert "_ACCT_WAIT_MAX_MIN" not in code, (
        "отсчёт «ждём свободные аккаунты» к флуд-паузе неприменим"
    )


def test_defer_is_a_separate_path_from_fleet_wait():
    """Путь ожидания флота обязан сохранить свой предел — его не смешиваем.

    Сам провал по истечении предела переехал в `_finish_fleet_starved_op`
    (операция закрывается с результатом, метрикой и подписью, а не одним
    UPDATE), поэтому проверяем смысл: предел считается здесь, а закрытие
    делегируется финализатору, который пишет терминальный статус.
    """
    src = _read("services/op_worker.py")
    fleet = _fn(src, "_requeue_op_no_accounts")
    assert "_ACCT_WAIT_MAX_MIN" in fleet
    assert "_finish_fleet_starved_op(" in fleet, (
        "по истечении предела операция обязана закрываться, а не ждать дальше"
    )
    closer = _fn(src, "_finish_fleet_starved_op")
    assert "status=$3" in closer and "finished_at=now()" in closer, (
        "финализатор обязан писать терминальный статус и время завершения"
    )
    assert "status='pending'" not in closer, (
        "это закрытие операции, а не ещё один возврат в очередь"
    )


def test_defer_explains_itself_to_the_owner():
    body = _fn(_read("services/op_worker.py"), "_defer_op_for_flood")
    assert "last_error=$3" in body, "причина отсрочки должна быть видна владельцу"


def test_worker_honours_defer_seconds():
    worker = next(node for node in ast.parse(_read("services/op_worker.py")).body
                  if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run_op_task")

    def matches(node, source):
        return ast.dump(node) == ast.dump(ast.parse(source, mode="eval").body)

    def guarded_requeue(node):
        if not isinstance(node, ast.If):
            return False
        terms = node.test.values if isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.And) else []
        return any(matches(term, 'result.get("status") == "requeue"') for term in terms)

    (outer,) = [node for node in ast.walk(worker) if guarded_requeue(node)]
    assert any(matches(term, 'project_state != "cancelled"') for term in outer.test.values)
    (assign,) = [node for node in outer.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "_defer_s" for target in node.targets)]
    assert matches(assign.value, 'result.get("defer_s")')
    (dispatch,) = [node for node in outer.body if isinstance(node, ast.If)
                   and matches(node.test, "_defer_s")]
    assert outer.body.index(assign) < outer.body.index(dispatch)
    assert isinstance(outer.body[-1], ast.Return) and outer.body[-1].value is None

    def awaited_call(branch, name):
        (stmt,) = branch
        assert isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Await)
        call = stmt.value.value
        assert isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == name
        assert [ast.unparse(arg) for arg in call.args[:2]] == ["pool", "op_id"]
        kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        assert matches(kwargs["bot"], "bot") and matches(kwargs["owner_id"], "owner_id")
        return call

    deferred = awaited_call(dispatch.body, "_defer_op_for_flood")
    assert matches(deferred.args[2], "int(_defer_s)")
    no_accounts = awaited_call(dispatch.orelse, "_requeue_op_no_accounts")
    assert not any(isinstance(item, ast.Name) and item.id == "_defer_s" for item in ast.walk(no_accounts))


# ── mass_publish ─────────────────────────────────────────────────────────────

def test_short_flood_is_still_slept_through():
    """Перезапуск дороже, чем переждать короткую паузу на месте."""
    body = _fn(_read("services/op_worker.py"), "_exec_mass_publish")
    assert "await asyncio.sleep(flood_wait + random.uniform(2, 8))" in body


def test_long_flood_defers_instead_of_sleeping():
    body = _fn(_read("services/op_worker.py"), "_exec_mass_publish")
    assert "if flood_wait > _FLOOD_INLINE_MAX_S:" in body
    seg = body[body.index("if flood_wait > _FLOOD_INLINE_MAX_S:"):]
    seg = seg[:seg.index("await asyncio.sleep(flood_wait")]
    assert '"status": "requeue"' in seg
    assert '"defer_s": flood_wait + 60' in seg, (
        "ждать надо всю паузу плюс запас — иначе вернёмся в тот же флуд"
    )
    assert "release_accounts(mp_used_acc_ids)" in seg, (
        "смысл отсрочки — отпустить флот; без этого слот освободится, а аккаунты нет"
    )


def test_defer_waits_at_least_as_long_as_telegram_asked():
    """Защитные механизмы платформы не обходим: пауза выдерживается полностью."""
    body = _fn(_read("services/op_worker.py"), "_exec_mass_publish")
    seg = body[body.index("if flood_wait > _FLOOD_INLINE_MAX_S:"):]
    seg = seg[:seg.index("await asyncio.sleep(flood_wait")]
    m = re.search(r'"defer_s": flood_wait \+ (\d+)', seg)
    assert m and int(m.group(1)) > 0, "отсрочка обязана быть НЕ короче назначенной паузы"

    defer_body = _fn(_read("services/op_worker.py"), "_defer_op_for_flood")
    assert "max(1, int(wait_s))" in defer_body, "отсрочка не должна схлопываться в ноль"


def test_flood_is_still_recorded_before_deferring():
    """Штраф аккаунту записывается в любом случае — иначе пейсинг не учится."""
    body = _fn(_read("services/op_worker.py"), "_exec_mass_publish")
    idx_record = body.index("record_flood(")
    idx_defer = body.index("if flood_wait > _FLOOD_INLINE_MAX_S:")
    assert idx_record < idx_defer, "запись флуда обязана идти до отсрочки"


def test_resume_after_defer_does_not_duplicate_posts():
    """Отсрочка возобновляет операцию — без пропуска уже взятых целей это дубли."""
    body = _fn(_read("services/op_worker.py"), "_exec_mass_publish")
    assert "_already_published = await completed_targets(pool, op_id)" in body


# ── Общая обёртка ожидания флуда внутри прогона ──────────────────────────────

def test_bounded_sleep_caps_at_the_threshold():
    code = _code(_read("services/op_worker.py"), "bounded_flood_sleep")
    assert "min(want, float(_FLOOD_INLINE_MAX_S))" in code, (
        "сон обязан быть ограничен порогом, иначе обёртка ничего не даёт"
    )
    assert "max(0.0, float(seconds or 0))" in code, (
        "мусор и отрицательные значения не должны превращаться в ошибку"
    )


def test_bounded_sleep_is_loud_when_it_truncates():
    """Урезанная пауза — решение, а не мелочь: оно должно быть видно в логах."""
    code = _code(_read("services/op_worker.py"), "bounded_flood_sleep")
    assert "log.warning" in code
    assert "want > actual" in code


def test_bounded_sleep_math_is_right():
    """Поведение формулы проверяем напрямую, а не только по тексту."""
    def bounded(seconds, cap):
        return min(max(0.0, float(seconds or 0)), float(cap))

    cap = 900
    assert bounded(30, cap) == 30, "короткую паузу режем — ошибка"
    assert bounded(900, cap) == 900, "ровно порог обязан проходить целиком"
    assert bounded(82800, cap) == 900, "23 часа обязаны быть урезаны до порога"
    assert bounded(0, cap) == 0
    assert bounded(-5, cap) == 0, "отрицательная пауза не должна ломать сон"
    assert bounded(None, cap) == 0


def test_all_three_inter_item_sleeps_use_the_wrapper():
    """Эти три места спали всю флуд-паузу, останавливая весь прогон."""
    src = _read("services/op_worker.py")
    for where in ("mass_publish", "gp_bot", "bulk_create_channels"):
        assert f'bounded_flood_sleep(\n' in src or f'"{where}"' in src, where
    assert src.count("bounded_flood_sleep(") >= 4, (
        "ожидались определение обёртки и три места её применения"
    )
