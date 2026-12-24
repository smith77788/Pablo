"""Определение протокола прокси при импорте и исправление его при проверке.

Две двери, обе — поверх ``services/proxy_format.detect_proxy_scheme``:

* ``detect_schemes`` — для строк, вставленных БЕЗ схемы
  (``host:port:login:password``): протокол определяется рукопожатием до DC
  Telegram, и в базу ложится тот, которым прокси реально отвечает. Время
  ограничено общим бюджетом: экран ждёт ответа, а у поставщика бывают списки
  на сотни строк. Не успевшие остаются SOCKS5 «не проверен» — их доведёт
  обычная проверка.
* ``heal_proxy_scheme`` — для сохранённого прокси, который не ответил по
  своей схеме. Частая причина — неверно указанный тип (HTTP-прокси, записанный
  как SOCKS5). Раньше такой прокси навсегда числился мёртвым, и привязанные к
  нему аккаунты стояли. Если другой протокол отвечает, запись исправляется —
  IP остаётся тем же, поэтому сессии аккаунтов это не задевает.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)

# Бюджет определения при импорте: мини-апп ждёт ответа ~30 с.
IMPORT_DETECT_BUDGET_S = 18.0
IMPORT_DETECT_CONCURRENCY = 32
IMPORT_DETECT_TIMEOUT_S = 4.0


async def detect_schemes(urls: list[str], *, budget_s: float = IMPORT_DETECT_BUDGET_S,
                         concurrency: int = IMPORT_DETECT_CONCURRENCY,
                         timeout_s: float = IMPORT_DETECT_TIMEOUT_S) -> dict[str, dict]:
    """Определить протокол для списка строк. Возвращает ``{исходная строка:
    результат detect_proxy_scheme}`` только для тех, что УСПЕЛИ проверку;
    не успевшие в бюджет в словарь не попадают (это «не проверен», а не «мёртв»).
    """
    from services.proxy_format import detect_proxy_scheme

    if not urls:
        return {}
    sem = asyncio.Semaphore(max(1, concurrency))
    out: dict[str, dict] = {}

    async def _one(u: str) -> None:
        async with sem:
            # Строки сюда приходят канонизированными, со схемой по умолчанию:
            # владелец её не указывал, поэтому пробуются все протоколы.
            out[u] = await detect_proxy_scheme(u, timeout=timeout_s, any_scheme=True)

    tasks = [asyncio.create_task(_one(u)) for u in urls]
    done, pending = await asyncio.wait(tasks, timeout=budget_s)
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    for t in done:
        exc = t.exception()
        if exc is not None:
            log.debug("detect_schemes: %s", type(exc).__name__)
    return out


# Прокси, не ответивший быстрее этой доли тайм-аута, скорее мёртв, чем записан
# не тем протоколом: несовпадение протокола даёт мгновенный отказ рукопожатия,
# а мёртвый адрес — ожидание до тайм-аута. Перебирать протоколы на мёртвых —
# это лишние десятки секунд на «Проверить все».
FAST_FAIL_SHARE = 0.8
# Тайм-аут по умолчанию у proxy_selector.probe_proxy.
PROBE_TIMEOUT_S = 10.0


def worth_rechecking(elapsed_s: float, timeout_s: float) -> bool:
    return elapsed_s < timeout_s * FAST_FAIL_SHARE


async def heal_proxy_scheme(pool, owner_id: int, proxy_id: int, stored_url: str,
                            *, timeout_s: float = 6.0) -> dict | None:
    """Перепроверить протокол сохранённого прокси и исправить запись.

    Возвращает ``{"from": старая схема, "to": новая, "latency_ms": …}``, если
    протокол исправлен; None — если другой протокол тоже не отвечает или
    запись исправить нельзя (такой же прокси с правильной схемой уже есть у
    владельца — тогда это дубль, и решать, какой оставить, должен владелец).
    """
    from services.proxy_format import detect_proxy_scheme, try_parse_proxy
    from services.token_vault import decrypt_token, encrypt_token, proxy_fingerprint

    plain = decrypt_token(stored_url or "").strip()
    old = try_parse_proxy(plain)
    if old is None:
        return None
    res = await detect_proxy_scheme(old.url, timeout=timeout_s, recheck_scheme=True)
    if not res.get("ok") or res.get("scheme") == old.scheme:
        return None
    new_url = res["url"]
    try:
        updated = await pool.fetchval(
            """UPDATE user_proxies
                  SET proxy_url=$1, proxy_type=$2, proxy_fp=$3,
                      is_alive=TRUE, last_check=now()
                WHERE id=$4 AND owner_id=$5
                  AND NOT EXISTS (SELECT 1 FROM user_proxies d
                                   WHERE d.owner_id=$5 AND d.proxy_fp=$3
                                     AND d.id<>$4)
            RETURNING id""",
            encrypt_token(new_url), res["scheme"], proxy_fingerprint(new_url),
            proxy_id, owner_id)
    except Exception:
        log.warning("heal_proxy_scheme: запись не удалась proxy=%s", proxy_id,
                    exc_info=True)
        return None
    if not updated:
        return None
    log.info("proxy %s: протокол исправлен %s -> %s", proxy_id, old.scheme,
             res["scheme"])
    return {"from": old.scheme, "to": res["scheme"],
            "latency_ms": res.get("latency_ms")}


async def probe_and_heal(pool, owner_id: int, proxy_id: int, stored_url: str,
                         *, probe_timeout_s: float = PROBE_TIMEOUT_S) -> dict:
    """Проверка живости как прежде (``probe_proxy``) плюс исправление протокола
    при быстром отказе. Возвращает результат probe с ключом ``healed``."""
    from services.proxy_selector import probe_proxy

    t0 = time.monotonic()
    res = dict(await probe_proxy(stored_url))
    res["healed"] = None
    if res.get("ok"):
        return res
    if not worth_rechecking(time.monotonic() - t0, probe_timeout_s):
        return res
    healed = await heal_proxy_scheme(pool, owner_id, proxy_id, stored_url)
    if healed:
        res.update({"ok": True, "error": None, "healed": healed,
                    "latency_ms": healed.get("latency_ms")})
    return res


# ── Ввод прокси в боте ───────────────────────────────────────────────────────
# Тот же разбор и то же определение протокола, что в мини-аппе. Живёт здесь, а
# не в обработчике бота: обработчик держит только диалог.
BOT_FORMATS_HINT = (
    "<code>socks5://login:pass@1.2.3.4:1080</code>\n"
    "<code>http://1.2.3.4:8080</code>\n"
    "<code>1.2.3.4:1080:login:pass</code>\n"
    "<code>login:pass@1.2.3.4:1080</code>\n"
    "<code>tg://proxy?server=…&amp;port=…&amp;secret=…</code> (MTProto)\n"
    "Без схемы протокол (SOCKS5, HTTP или SOCKS4) определится проверкой."
)


def normalize_proxy_line(url: str) -> str | None:
    """Строка прокси (со схемой или в формате поставщика) → каноническая
    запись; None — если не разбирается. Разбор — services/proxy_format."""
    from services.proxy_format import try_parse_proxy
    parsed = try_parse_proxy(url)
    return parsed.url if parsed else None


async def resolve_proxy_input(raw: str) -> str | None:
    """Одна строка из чата → URL для сохранения. Без схемы — протокол
    рукопожатием; не ответил — остаётся SOCKS5 (уточнит «Проверить»)."""
    url = normalize_proxy_line(raw)
    if url and "://" not in raw:
        from services.proxy_format import detect_proxy_scheme
        res = await detect_proxy_scheme(url, timeout=6.0, any_scheme=True)
        if res.get("ok"):
            url = res["url"]
    return url


def parse_bulk_proxy_lines(lines: list[str]) -> tuple[list[tuple[str, str | None]], set[str], int]:
    """Строки «прокси|метка» → (записи, строки без схемы, число неразобранных)."""
    entries: list[tuple[str, str | None]] = []
    schemeless: set[str] = set()
    invalid = 0
    for line in lines:
        url, _, label = line.partition("|")
        url, label = url.strip(), (label.strip() or None)
        norm = normalize_proxy_line(url)
        if norm:
            entries.append((norm, label))
            if "://" not in url:
                schemeless.add(norm)
        else:
            invalid += 1
    return entries, schemeless, invalid


async def detect_bulk_schemes(entries: list[tuple[str, str | None]],
                              schemeless: set[str]) -> list[tuple[str, str | None]]:
    """Протокол строк без схемы — рукопожатием (тот же бюджет, что в мини-аппе)."""
    if not schemeless:
        return entries
    found = await detect_schemes(sorted(schemeless))
    return [((found[u]["url"] if found.get(u, {}).get("ok") else u), lb)
            for u, lb in entries]
