"""Async Telegram Bot API wrapper for managed (target) bots."""

from __future__ import annotations
import asyncio
import logging
import aiohttp
from config import MAX_CONCURRENT

_semaphore: asyncio.Semaphore | None = None

TG = "https://api.telegram.org/bot{token}/{method}"
TG_FILE = "https://api.telegram.org/file/bot{token}/{file_path}"


def api_url(token: str, method: str, base: str | None = None) -> str:
    """Адрес метода Bot API. Единственная дверь: токен расшифровывается ЗДЕСЬ.

    `managed_bots.token` хранится зашифрованным (token_vault). Вызывающие
    читают колонку по-разному — где-то через db.fetch_bots, которая
    расшифровывает, где-то сырым SELECT, — и половина мест про расшифровку
    забывала. Шифротекст в адресе даёт «/botENC:…/», Telegram отвечает 401, и
    функция выглядит просто сломанной: «команды бота не показываются»,
    «вебхук не ставится». Единственный надёжный ответ — расшифровывать в самой
    последней точке, через которую проходят все.

    decrypt_token — passthrough для строк без метки ENC:, поэтому уже
    расшифрованный токен проходит без изменений, а двойного расшифрования не
    бывает.
    """
    from services.token_vault import decrypt_token

    plain = decrypt_token(token or "")
    if base:
        # Другой шлюз того же Bot API — бета, где новые методы появляются
        # раньше (HTML-виджеты Bot API 10.4: services/bot_widgets.py).
        return f"{base.rstrip('/')}/bot{plain}/{method}"
    return TG.format(token=plain, method=method)

_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_MAX_RETRIES = 3
_BASE_BACKOFF = 1.0

# ── Потолок на ВСТРОЕННЫЙ сон по 429 ─────────────────────────────────────────
# Telegram отдаёт ботам retry_after и в сотни секунд (рассылка по многим чатам,
# лимит на бота целиком). Спать ровно столько, сколько он попросил, — значит
# повесить вызывающего (рассылку, воронку, релей оператору) на всё это время,
# а с тремя ретраями подряд — втрое дольше.
#
# Уважать паузу надо, но ждать должна ОЧЕРЕДЬ, а не занятый исполнитель. Поэтому
# клиент сам отсыпает только короткие паузы (их дешевле переждать на месте, чем
# перепланировать), а длинную ОТДАЁТ НАВЕРХ нетронутой: в ответе остаётся
# настоящий parameters.retry_after, и вызывающий переносит задачу.
_MAX_INLINE_RETRY_AFTER_S = 30


def retry_after_of(data: dict | None) -> int | None:
    """Пауза из ответа Telegram (parameters.retry_after) — или None.

    Единственное место, где это поле читается: Telegram присылает
    ``"parameters": null`` наравне с объектом, и ``data["parameters"]["..."]``
    на таком ответе падает AttributeError внутри ретрай-цикла.
    """
    if not isinstance(data, dict):
        return None
    params = data.get("parameters") or {}
    if not isinstance(params, dict):
        return None
    raw = params.get("retry_after")
    if raw is None:
        return None
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return None


log = logging.getLogger(__name__)


def _sem() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(MAX_CONCURRENT)
    return _semaphore


async def _call(
    session: aiohttp.ClientSession, token: str, method: str, *,
    api_base: str | None = None, retry_ambiguous: bool = True, **params
) -> dict:
    """Call Bot API with automatic retry on network errors and 429/5xx.

    Retries up to 3 times with exponential backoff for transient errors.
    Respects Telegram's retry_after header on 429 responses.
    api_base — другой шлюз Bot API (бета), иначе обычный api.telegram.org.
    """
    url = api_url(token, method, api_base)
    payload = {k: v for k, v in params.items() if v is not None}
    last_error = None
    # A non-idempotent publication must not let a redirect replay the POST.
    request_options = {} if retry_ambiguous else {"allow_redirects": False}
    unknown = {"ok": False, "error_code": 0, "outcome_unknown": True,
               "description": "Telegram delivery outcome is unknown"}

    for attempt in range(_MAX_RETRIES):
        try:
            async with _sem():
                async with session.post(
                    url, json=payload, timeout=aiohttp.ClientTimeout(total=15),
                    **request_options,
                ) as resp:
                    http_status = resp.status
                    try:
                        data = await resp.json()
                    except ValueError:
                        if not retry_ambiguous:
                            return unknown
                        raise

            if not retry_ambiguous:
                if not isinstance(data, dict):
                    return unknown
                if http_status == 200 and data.get("ok") is True:
                    return data
                code = data.get("error_code")
                # A transport/gateway status is not an explicit Bot API rejection.
                if not (data.get("ok") is False and type(code) is int
                        and code == http_status and code in {400, 401, 403, 404, 429}):
                    return unknown
                # Let the operation handle confirmed 429 via its cancellation-aware wait.
                return data

            # Ответ не-объектом (шлюз/прокси вместо Telegram) — дальше по коду
            # везде .get(); приводим к понятной форме, а не падаем AttributeError.
            if not isinstance(data, dict):
                return {
                    "ok": False,
                    "error_code": http_status,
                    "description": f"Неожиданный ответ Telegram (HTTP {http_status})",
                }

            status = data.get("error_code", 0) or http_status
            if status in _RETRYABLE_STATUSES or not data.get("ok"):
                if status == 429:
                    retry_after = retry_after_of(data)
                    if retry_after is None:
                        retry_after = 5
                    # Длинную паузу на месте не отсыпаем: возвращаем ответ как
                    # есть — в нём настоящий retry_after, и вызывающий перенесёт
                    # задачу вместо того, чтобы стоять.
                    if retry_after > _MAX_INLINE_RETRY_AFTER_S:
                        log.info(
                            "bot_api %s: Telegram просит ждать %dс (> %dс) — "
                            "отдаём наверх для переноса, не спим",
                            method,
                            retry_after,
                            _MAX_INLINE_RETRY_AFTER_S,
                        )
                        return data
                    log.debug(
                        "bot_api %s rate-limited, sleeping %ds (attempt %d/%d)",
                        method,
                        retry_after,
                        attempt + 1,
                        _MAX_RETRIES,
                    )
                    if attempt < _MAX_RETRIES - 1:
                        await asyncio.sleep(retry_after)
                        continue
                    # All retries exhausted on 429 — return the real response so
                    # callers (send_message / send_photo) can propagate retry_after
                    return data
                if status in (500, 502, 503, 504) and attempt < _MAX_RETRIES - 1:
                    backoff = _BASE_BACKOFF * (2**attempt)
                    log.debug(
                        "bot_api %s HTTP %d, retrying in %.1fs (attempt %d/%d)",
                        method,
                        status,
                        backoff,
                        attempt + 1,
                        _MAX_RETRIES,
                    )
                    await asyncio.sleep(backoff)
                    continue
                # Non-retryable error — return as-is
                return data
            return data

        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            # Исключение клиента может содержать полный URL с токеном.
            last_error = type(e).__name__
            if not retry_ambiguous:
                return unknown
            if attempt < _MAX_RETRIES - 1:
                backoff = _BASE_BACKOFF * (2**attempt)
                log.debug(
                    "bot_api %s network error, retrying in %.1fs: %s",
                    method,
                    backoff,
                    last_error,
                )
                await asyncio.sleep(backoff)
                continue
            log.warning(
                "bot_api %s failed after %d retries: %s", method, _MAX_RETRIES, last_error
            )

    # All retries exhausted
    return {
        "ok": False,
        "error_code": 0,
        "description": f"Network error after {_MAX_RETRIES} retries: {last_error}",
    }


# ── Bot info ──────────────────────────────────────────────────────────────


async def get_me(session: aiohttp.ClientSession, token: str) -> dict | None:
    data = await _call(session, token, "getMe")
    return data.get("result") if data.get("ok") else None


# Ответы getMe, которыми Telegram прямо говорит «такого токена нет».
TOKEN_REVOKED_CODES = (401, 404)


def token_rejected(error_code, description: str = "") -> bool:
    """Telegram отказал по самому токену бота — одно правило для всех мест.

    401 — токен отозван, 404 — Telegram не знает такого бота (удалён или
    токен перепечатан с ошибкой): на любом методе это «бот недоступен», а не
    сбой сети или ошибка получателя. Раньше опрос бота и рассылка понимали
    только 401: на 404 опрос долбил Telegram каждые 10 секунд без отступа, а
    рассылка добивала всю аудиторию одной и той же ошибкой.

    НЕ для решения удалить бота: там `check_alive` остаётся на одном 401 —
    404 на всех ботах разом даёт и неверный адрес API, а удаление необратимо.
    """
    try:
        code = int(error_code or 0)
    except (TypeError, ValueError):
        code = 0
    return code in TOKEN_REVOKED_CODES or "unauthorized" in (description or "").lower()


async def token_state(session: aiohttp.ClientSession, token: str) -> str:
    """'ok' | 'revoked' | 'transient' — что getMe говорит о токене бота.

    `get_me` отдаёт None и на отозванном токене, и на сетевой ошибке, 5xx,
    флуде. Решения вида «токен мёртв — пометить провалом навсегда» по нему
    принимать нельзя: минута недоступности Telegram хоронила отложенные и
    идущие рассылки. 'revoked' — только 401/404, всё остальное — 'transient'.
    """
    return (await get_me_state(session, token))[0]


async def get_me_state(session: aiohttp.ClientSession,
                       token: str) -> "tuple[str, dict | None]":
    """(состояние как у `token_state`, данные бота или None) одним getMe."""
    data = await _call(session, token, "getMe")
    if data.get("ok") and data.get("result"):
        return "ok", data["result"]
    try:
        code = int(data.get("error_code") or 0)
    except (TypeError, ValueError):
        code = 0
    return ("revoked" if code in TOKEN_REVOKED_CODES else "transient"), None


# ── Profile editing ───────────────────────────────────────────────────────


async def set_name(
    session: aiohttp.ClientSession, token: str, name: str, language_code: str = ""
) -> bool:
    data = await _call(
        session, token, "setMyName", name=name, language_code=language_code or None
    )
    return data.get("ok", False)


async def set_description(
    session: aiohttp.ClientSession,
    token: str,
    description: str,
    language_code: str = "",
) -> bool:
    data = await _call(
        session,
        token,
        "setMyDescription",
        description=description,
        language_code=language_code or None,
    )
    return data.get("ok", False)


async def set_short_description(
    session: aiohttp.ClientSession,
    token: str,
    short_description: str,
    language_code: str = "",
) -> bool:
    data = await _call(
        session,
        token,
        "setMyShortDescription",
        short_description=short_description,
        language_code=language_code or None,
    )
    return data.get("ok", False)


async def get_my_name(
    session: aiohttp.ClientSession, token: str, language_code: str = ""
) -> str:
    data = await _call(session, token, "getMyName", language_code=language_code or None)
    return data.get("result", {}).get("name", "") if data.get("ok") else ""


async def get_my_description(
    session: aiohttp.ClientSession, token: str, language_code: str = ""
) -> str:
    data = await _call(
        session, token, "getMyDescription", language_code=language_code or None
    )
    return data.get("result", {}).get("description", "") if data.get("ok") else ""


async def get_my_short_description(
    session: aiohttp.ClientSession, token: str, language_code: str = ""
) -> str:
    data = await _call(
        session, token, "getMyShortDescription", language_code=language_code or None
    )
    return data.get("result", {}).get("short_description", "") if data.get("ok") else ""


async def get_localized_profiles(
    session: aiohttp.ClientSession, token: str, langs, concurrency: int = 8,
) -> list[dict]:
    """Имя, описание и краткое описание бота по каждому языку из `langs`.

    Три чтения на язык. Экран мультигео мини-аппа делал их ПОСЛЕДОВАТЕЛЬНО:
    11 языков × 3 = 33 запроса к Telegram подряд в одном HTTP-запросе — секунды
    ожидания на открытие экрана, а при медленном Telegram (потолок `_call` —
    15 с на запрос) минуты. Здесь — параллельно с потолком одновременности
    (бот в Telegram, как и раньше, видит те же 33 чтения). Порядок языков
    сохраняется; язык без единого заполненного поля пропускается; сбой чтения
    одного поля — пустое поле, а не провал экрана.
    """
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def _one(fn, lc):
        async with sem:
            try:
                return await fn(session, token, lc)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("get_localized_profiles %s(%s): %s", fn.__name__, lc, e)
                return ""

    langs = list(langs)
    vals = await asyncio.gather(*(
        _one(fn, lc) for lc in langs
        for fn in (get_my_name, get_my_description, get_my_short_description)))
    out = []
    for i, lc in enumerate(langs):
        name, desc, short = vals[3 * i: 3 * i + 3]
        if name or desc or short:
            out.append({"lang": lc or "default", "name": name,
                        "description": desc, "short_description": short})
    return out


async def set_photo(
    session: aiohttp.ClientSession,
    token: str,
    photo_bytes: bytes,
    filename: str = "photo.jpg",
) -> bool:
    """Upload raw photo bytes to the managed bot via multipart form.

    Идёт мимо ``_call`` (там JSON, а здесь multipart), поэтому ретраи и разбор
    ошибок продублированы здесь же. Без них единственный обрыв сети на загрузке
    аватара улетал вызывающему СЫРЫМ исключением — в отличие от всех соседних
    методов файла, которые возвращают bool. Как и в ``_call``, длинную паузу по
    429 на месте не отсыпаем.
    """
    url = api_url(token, "setMyPhoto")
    for attempt in range(_MAX_RETRIES):
        try:
            form = aiohttp.FormData()
            form.add_field(
                "photo", photo_bytes, filename=filename, content_type="image/jpeg"
            )
            async with _sem():
                async with session.post(
                    url, data=form, timeout=aiohttp.ClientTimeout(total=30)
                ) as resp:
                    http_status = resp.status
                    data = await resp.json()
            if not isinstance(data, dict):
                log.warning("bot_api setMyPhoto: неожиданный ответ HTTP %d", http_status)
                return False
            if data.get("ok"):
                return True
            status = data.get("error_code", 0) or http_status
            if status == 429:
                retry_after = retry_after_of(data) or 5
                if retry_after > _MAX_INLINE_RETRY_AFTER_S or attempt >= _MAX_RETRIES - 1:
                    log.info(
                        "bot_api setMyPhoto: Telegram просит ждать %dс — не спим",
                        retry_after,
                    )
                    return False
                await asyncio.sleep(retry_after)
                continue
            if status in (500, 502, 503, 504) and attempt < _MAX_RETRIES - 1:
                await asyncio.sleep(_BASE_BACKOFF * (2**attempt))
                continue
            log.warning(
                "bot_api setMyPhoto: %s", str(data.get("description", ""))[:120]
            )
            return False
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            if attempt < _MAX_RETRIES - 1:
                await asyncio.sleep(_BASE_BACKOFF * (2**attempt))
                continue
            log.warning("bot_api setMyPhoto failed after %d retries: %s",
                        _MAX_RETRIES, e)
    return False


async def send_photo_file(session: aiohttp.ClientSession, token: str, chat_id: int,
                          data: bytes, mime: str = "image/jpeg", caption: str = "") -> bool:
    """Отправить фото файлом (multipart): для снимка, которого нет в интернете.

    Одна попытка без повторов: это дополнение к ответу (фото товара), и
    повторная отправка того же снимка клиенту хуже, чем его отсутствие."""
    form = aiohttp.FormData()
    form.add_field("chat_id", str(int(chat_id)))
    if caption:
        form.add_field("caption", caption)
        form.add_field("parse_mode", "HTML")
    ext = {"image/png": "png", "image/webp": "webp"}.get(mime, "jpg")
    form.add_field("photo", data, filename=f"photo.{ext}", content_type=mime)
    try:
        async with _sem():
            async with session.post(api_url(token, "sendPhoto"), data=form,
                                    timeout=aiohttp.ClientTimeout(total=60)) as resp:
                out = await resp.json()
        return bool(isinstance(out, dict) and out.get("ok"))
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
        log.warning("bot_api sendPhoto файлом не ушло: %s", type(e).__name__)
        return False


async def delete_my_photo(session: aiohttp.ClientSession, token: str) -> bool:
    data = await _call(session, token, "deleteMyPhoto")
    return data.get("ok", False)


# ── Webhooks ──────────────────────────────────────────────────────────────


async def close_forum_topic(session: aiohttp.ClientSession, token: str,
                             chat_id: int, thread_id: int) -> dict:
    """Закрыть тему форума. Ответ Telegram отдаётся как есть."""
    return await _call(session, token, "closeForumTopic",
                       chat_id=chat_id, message_thread_id=int(thread_id))


async def reopen_forum_topic(session: aiohttp.ClientSession, token: str,
                             chat_id: int, thread_id: int) -> dict:
    """Открыть тему форума заново."""
    return await _call(session, token, "reopenForumTopic",
                       chat_id=chat_id, message_thread_id=int(thread_id))


def topic_is_gone(data: dict | None) -> bool:
    """Телеграм говорит, что темы больше нет (а не что ему плохо).

    Это разные вещи: темы нет — запись о ней честно уходит в архив; «не
    смог» — запись остаётся открытой, иначе журнал обещает закрытую тему,
    которая в супергруппе открыта.
    """
    if not isinstance(data, dict) or data.get("ok"):
        return False
    if data.get("outcome_unknown"):
        return False
    if int(data.get("error_code") or 0) not in (400, 403):
        return False
    text = str(data.get("description") or "").lower()
    return any(mark in text for mark in (
        "topic_not_modified", "topic not found", "topic_id_invalid",
        "message thread not found", "chat not found"))


async def set_webhook(session: aiohttp.ClientSession, token: str, url: str) -> dict:
    return await _call(
        session,
        token,
        "setWebhook",
        url=url,
        # my_chat_member обязателен: это единственное обновление, из которого
        # видно, что человек заблокировал бота. Без него бот на вебхуке не
        # узнает об этом никогда, и рассылки продолжат бить в 403.
        allowed_updates=["message", "callback_query", "chat_member",
                         "my_chat_member"],
    )


async def delete_webhook(session: aiohttp.ClientSession, token: str) -> dict:
    return await _call(session, token, "deleteWebhook")


async def set_chat_menu_button(
    session: aiohttp.ClientSession, token: str, *,
    text: str | None = None, web_app_url: str | None = None,
) -> dict:
    """Кнопка меню бота. С web_app_url — открывает мини-апп (для бота-зеркала);
    без него — сброс к стандартной кнопке (при отключении зеркала)."""
    if web_app_url:
        menu_button = {"type": "web_app", "text": (text or "Панель")[:64],
                       "web_app": {"url": web_app_url}}
    else:
        menu_button = {"type": "default"}
    return await _call(session, token, "setChatMenuButton", menu_button=menu_button)


async def get_webhook_info(session: aiohttp.ClientSession, token: str) -> dict:
    data = await _call(session, token, "getWebhookInfo")
    return data.get("result", {}) if data.get("ok") else {}


# ── Audience collection ───────────────────────────────────────────────────


class UpdatesUnavailable(Exception):
    """getUpdates невозможен для этого бота. Текст — готовое объяснение владельцу."""


def _updates_conflict(data: dict) -> str | None:
    """Причина, по которой getUpdates не сработает, или None.

    Telegram отвечает 409 Conflict, когда у бота включён вебхук: два способа
    получать обновления одновременно не работают, и это НЕ временный сбой —
    повтор не поможет, пока вебхук стоит.

    Раньше такой ответ просто превращался в пустой список: сбор аудитории
    показывал владельцу «Новых пользователей: +0» и выглядел успешным, хотя не
    прочитал ни одного обновления и прочитать не мог. Молчаливый ноль хуже
    ошибки: по нему кажется, что писать боту никто не начинал.
    """
    if data.get("ok"):
        return None
    desc = str(data.get("description") or "").lower()
    if data.get("error_code") == 409 or "webhook is active" in desc:
        return ("У этого бота включён вебхук — Telegram не отдаёт обновления "
                "через getUpdates, пока он стоит. Аудитория у такого бота "
                "набирается сама из входящих сообщений; разовый сбор доступен "
                "после отключения вебхука.")
    return None


async def fetch_updates(session: aiohttp.ClientSession, token: str) -> list[dict]:
    """Pull up to 100 pending updates.

    Бросает UpdatesUnavailable, если getUpdates у этого бота невозможен, —
    вызывающий обязан сказать владельцу причину, а не показать пустой сбор.
    """
    data = await _call(session, token, "getUpdates", offset=0, limit=100, timeout=0)
    reason = _updates_conflict(data)
    if reason:
        raise UpdatesUnavailable(reason)
    return data.get("result", []) if data.get("ok") else []


async def scan_all_users(
    session: aiohttp.ClientSession,
    token: str,
    start_offset: int = 0,
    max_batches: int = 50,
) -> tuple[list[dict], int]:
    """Собрать пользователей из ожидающих обновлений, НЕ подтверждая их.

    Возвращает (список без дублей, наибольший update_id). Этот update_id —
    только для показа: сохранять его как оффсет НЕЛЬЗЯ, иначе обновления
    пропадут для автоответчика.

    ЧТО БЫЛО. Функция листала обновления пачками, и каждая следующая просьба
    шла с `offset = последний + 1`. Для Telegram это ПОДТВЕРЖДЕНИЕ: всё, что
    раньше этого номера, он забывает и больше не отдаёт никому. А очередь
    обновлений у бота одна на всех.

    Значит нажатие «Сканировать все апдейты» съедало входящие сообщения,
    которых автоответчик ещё не разобрал: человек написал боту, сбор аудитории
    записал его в базу — и на этом всё. Ни авто-ответа, ни запуска воронки, ни
    `/start`, ни пересылки оператору. Подписчик остался без ответа навсегда, а
    владелец об этом не узнал: экран показывал успешный сбор.

    Листать при этом было незачем. Telegram хранит только НЕподтверждённые
    обновления, а автоответчик опрашивает бота каждые 10 секунд и подтверждает
    всё, что разобрал. Поэтому «50 пачек по 100» — это в лучшем случае одно
    десятисекундное окно: пятьдесят просьб уходили за тем, чего там нет.

    ЧТО СТАЛО. Одна просьба с `offset=0` — Telegram отдаёт ожидающие
    обновления и НИЧЕГО не забывает. Пользователей записываем, сами обновления
    остаются в очереди, и автоответчик разбирает их своим чередом.

    `start_offset` и `max_batches` сохранены для совместимости вызова и больше
    ни на что не влияют.
    """
    data = await _call(session, token, "getUpdates", offset=0, limit=100, timeout=0)
    reason = _updates_conflict(data)
    if reason:
        raise UpdatesUnavailable(reason)
    batch = data.get("result", []) if data.get("ok") else []

    seen: set[int] = set()
    users: list[dict] = []
    last_id = start_offset
    for upd in batch:
        uid_update = upd.get("update_id", 0)
        if uid_update > last_id:
            last_id = uid_update
        msg = (
            upd.get("message")
            or upd.get("edited_message")
            or upd.get("callback_query")
        )
        if not msg:
            continue
        from_user = msg.get("from") or {}
        uid = from_user.get("id")
        if not uid or uid in seen or from_user.get("is_bot"):
            continue
        seen.add(uid)
        users.append(
            {
                "user_id": uid,
                "username": from_user.get("username"),
                "first_name": from_user.get("first_name"),
                "last_name": from_user.get("last_name"),
                "language_code": from_user.get("language_code"),
            }
        )

    return users, last_id


def extract_users_from_updates(updates: list[dict]) -> list[dict]:
    """Parse unique users from a batch of Telegram updates."""
    seen: set[int] = set()
    users: list[dict] = []
    for upd in updates:
        msg = (
            upd.get("message") or upd.get("edited_message") or upd.get("callback_query")
        )
        if not msg:
            continue
        from_user = msg.get("from") or {}
        uid = from_user.get("id")
        if not uid or uid in seen or from_user.get("is_bot"):
            continue
        seen.add(uid)
        users.append(
            {
                "user_id": uid,
                "username": from_user.get("username"),
                "first_name": from_user.get("first_name"),
                "last_name": from_user.get("last_name"),
                "language_code": from_user.get("language_code"),
            }
        )
    return users


# ── Sending ───────────────────────────────────────────────────────────────


def _build_inline_keyboard(buttons: list[dict] | None) -> dict | None:
    """Build Telegram inline_keyboard from list of {text, url} dicts."""
    if not buttons:
        return None
    return {
        "inline_keyboard": [[{"text": b["text"], "url": b["url"]}] for b in buttons]
    }


async def send_message(
    session: aiohttp.ClientSession,
    token: str,
    chat_id: int,
    text: str,
    buttons: list[dict] | None = None,
    reply_markup: dict | None = None,
    disable_notification: bool = False,
    *,
    rich_message: dict | None = None,
    rich_fallback_text: str | None = None,
) -> tuple[bool, int | None]:
    """Returns (success, retry_after_seconds_or_None)."""
    params: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if disable_notification:
        params["disable_notification"] = True
    if reply_markup is not None:
        params["reply_markup"] = reply_markup
    elif buttons:
        kb = _build_inline_keyboard(buttons)
        if kb:
            params["reply_markup"] = kb
    if rich_message is not None:
        params.pop("text")
        params.pop("parse_mode")
        data = await send_rich_message(session, token, rich_message=rich_message,
                                       fallback_text=rich_fallback_text, **params)
    else:
        data = await _call(session, token, "sendMessage", **params)
    if data.get("ok"):
        return True, None
    error_code = data.get("error_code", 0)
    if error_code == 429:
        retry = retry_after_of(data) or 5
        return False, retry
    return False, None


# Категории, означающие, что ПОЛУЧАТЕЛЬ действительно недоступен: он
# заблокировал бота, удалил аккаунт или никогда не начинал диалог. Только на
# них подписчика можно выводить из аудитории (is_active=FALSE). Всё остальное —
# либо наша вина (кривой текст рассылки), либо недоступность Telegram, и живой
# подписчик за это выбывать не должен.
RECIPIENT_GONE = frozenset({"blocked", "deactivated", "not_started"})


def recipient_is_gone(category: str) -> bool:
    """Можно ли по этой категории выводить подписчика из аудитории."""
    return category in RECIPIENT_GONE


def classify_send_error(error_code: int, description: str) -> str:
    """Категория ошибки доставки для понятной статистики рассылки.

    Возвращает: 'flood' | 'blocked' | 'deactivated' | 'not_started' |
    'unauthorized' | 'unavailable' | 'bad_request' | 'other'.

    Три последние категории раньше сливались в 'other', и рассылка не могла
    отличить мёртвого подписчика от собственной сломанной разметки или от
    недоступного Telegram. Цена различия высокая: по 'other' подписчиков
    помечали неактивными, то есть одна незакрытая HTML-скобка в тексте
    выносила из аудитории ВСЕХ, кому её отправили.
    """
    d = (description or "").lower()
    if error_code == 429:
        return "flood"
    if "blocked" in d:
        return "blocked"
    if "deactivated" in d:
        return "deactivated"
    if "chat not found" in d or "user not found" in d or "can't initiate" in d or "bot can't initiate" in d:
        return "not_started"
    # Токен отозван/подменён: дальше бессмысленно бить по всей аудитории.
    if token_rejected(error_code, d):
        return "unauthorized"
    # Сеть/шлюз/Telegram лежит. error_code == 0 ставит _call, когда до Telegram
    # вообще не достучались.
    if error_code in (0, 500, 502, 503, 504) or "network error" in d:
        return "unavailable"
    # 400 с любым другим текстом — это МЫ прислали что-то не то (разметка,
    # длина, битый file_id). Получатель тут ни при чём.
    if error_code == 400:
        return "bad_request"
    return "other"


async def send_message_classified(
    session: aiohttp.ClientSession,
    token: str,
    chat_id: int,
    text: str,
    buttons: list[dict] | None = None,
    reply_markup: dict | None = None,
    disable_notification: bool = False,
) -> tuple[bool, int | None, str]:
    """Как send_message, но возвращает ещё категорию ошибки: (ok, retry_after, category)."""
    params: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if disable_notification:
        params["disable_notification"] = True
    if reply_markup is not None:
        params["reply_markup"] = reply_markup
    elif buttons:
        kb = _build_inline_keyboard(buttons)
        if kb:
            params["reply_markup"] = kb
    data = await _call(session, token, "sendMessage", **params)
    if data.get("ok"):
        return True, None, ""
    error_code = data.get("error_code", 0)
    cat = classify_send_error(error_code, data.get("description", ""))
    if error_code == 429:
        return False, retry_after_of(data) or 5, cat
    return False, None, cat


async def send_photo(
    session: aiohttp.ClientSession,
    token: str,
    chat_id: int,
    photo: str,
    caption: str = "",
    buttons: list[dict] | None = None,
    disable_notification: bool = False,
) -> tuple[bool, int | None]:
    """Send a photo by file_id. Returns (success, retry_after_seconds_or_None)."""
    params: dict = {"chat_id": chat_id, "photo": photo}
    if disable_notification:
        params["disable_notification"] = True
    if caption:
        params["caption"] = caption
        params["parse_mode"] = "HTML"
    kb = _build_inline_keyboard(buttons)
    if kb:
        params["reply_markup"] = kb
    data = await _call(session, token, "sendPhoto", **params)
    if data.get("ok"):
        return True, None
    error_code = data.get("error_code", 0)
    if error_code == 429:
        retry = retry_after_of(data) or 5
        return False, retry
    return False, None


async def send_photo_classified(
    session: aiohttp.ClientSession,
    token: str,
    chat_id: int,
    photo: str,
    caption: str = "",
    buttons: list[dict] | None = None,
    disable_notification: bool = False,
) -> tuple[bool, int | None, str]:
    """Как send_photo, но с категорией ошибки: (ok, retry_after, category).

    Нужен рассылке наравне с текстовым вариантом: без категории она не может
    отличить заблокировавшего бота подписчика от недоступного Telegram.
    """
    params: dict = {"chat_id": chat_id, "photo": photo}
    if disable_notification:
        params["disable_notification"] = True
    if caption:
        params["caption"] = caption
        params["parse_mode"] = "HTML"
    kb = _build_inline_keyboard(buttons)
    if kb:
        params["reply_markup"] = kb
    data = await _call(session, token, "sendPhoto", **params)
    if data.get("ok"):
        return True, None, ""
    error_code = data.get("error_code", 0)
    cat = classify_send_error(error_code, data.get("description", ""))
    if error_code == 429:
        return False, retry_after_of(data) or 5, cat
    return False, None, cat


# ── Batch operations ──────────────────────────────────────────────────────


async def batch_get_me(
    session: aiohttp.ClientSession, tokens: list[str]
) -> dict[str, dict | None]:
    """Call getMe on many bots concurrently. Returns {token: result}."""
    results = await asyncio.gather(
        *(get_me(session, t) for t in tokens), return_exceptions=True
    )
    return {
        token: (r if not isinstance(r, Exception) else None)
        for token, r in zip(tokens, results)
    }


# ── Liveness (жив / мёртв / неизвестно) ─────────────────────────────────────
#
# Для очистки флота «мёртв» и «временно недоступен» — РАЗНЫЕ исходы, и смешивать
# их нельзя: по первому бота удаляют, по второму не трогают. `get_me` для этого
# не годится — он отдаёт None и на отозванный токен, и на обрыв сети, то есть
# одна сетевая ошибка пометила бы живой флот на снос. Отличить можно только по
# коду: 401 (Unauthorized) — токен отозван / бот удалён, лечения нет; всё
# прочее не-ОК (сеть/Telegram лежит, 429, 5xx) — состояние НЕИЗВЕСТНО. Тот же
# fail-open, что у is_account_quarantined: сомнение — значит «не удалять».
BOT_ALIVE = "alive"
BOT_DEAD = "dead"
BOT_UNKNOWN = "unknown"


async def check_alive(session: aiohttp.ClientSession, token: str) -> str:
    """Статус бота по getMe: 'alive' | 'dead' (401) | 'unknown' (сеть/5xx/429).

    Только 'dead' пригоден для удаления. 'unknown' не удаляют никогда —
    иначе недоступность Telegram унесла бы живых ботов.
    """
    data = await _call(session, token, "getMe")
    if data.get("ok"):
        return BOT_ALIVE
    code = data.get("error_code", 0)
    desc = str(data.get("description") or "").lower()
    # Только 401, а не token_rejected: 'dead' ведёт к удалению, а 404 на всех
    # ботах разом даёт и неверный адрес API (см. token_rejected).
    if code == 401 or "unauthorized" in desc:
        return BOT_DEAD
    return BOT_UNKNOWN


async def batch_check_alive(
    session: aiohttp.ClientSession, tokens: list[str]
) -> list[str]:
    """check_alive по многим ботам разом. Список статусов в порядке tokens.

    Исключение исполнителя — это не «мёртв», а 'unknown': упавшую проверку
    нельзя трактовать как разрешение на удаление.
    """
    results = await asyncio.gather(
        *(check_alive(session, t) for t in tokens), return_exceptions=True
    )
    return [BOT_UNKNOWN if isinstance(r, Exception) else r for r in results]


# ── Commands ──────────────────────────────────────────────────────────────


class BotCommandsUnavailable(RuntimeError):
    """Telegram did not return an authoritative command list."""


async def get_my_commands(
    session: aiohttp.ClientSession, token: str, language_code: str = "",
    *, strict: bool = False,
) -> list[dict]:
    data = await _call(
        session, token, "getMyCommands", language_code=language_code or None
    )
    if not strict:
        return data.get("result", []) if data.get("ok") else []
    result = data.get("result")
    if data.get("ok") is not True or not isinstance(result, list) or any(
        not isinstance(command, dict)
        or not isinstance(command.get("command"), str) or not command["command"]
        or not isinstance(command.get("description"), str) or not command["description"]
        for command in result
    ):
        # Do not propagate arbitrary upstream descriptions into logs or client errors.
        raise BotCommandsUnavailable()
    return result


async def set_my_commands(
    session: aiohttp.ClientSession,
    token: str,
    commands: list[dict],
    language_code: str = "",
) -> bool:
    data = await _call(
        session,
        token,
        "setMyCommands",
        commands=commands,
        language_code=language_code or None,
    )
    return data.get("ok", False)


async def delete_my_commands(
    session: aiohttp.ClientSession, token: str, language_code: str = ""
) -> bool:
    data = await _call(
        session, token, "deleteMyCommands", language_code=language_code or None
    )
    return data.get("ok", False)


async def batch_set_commands(
    session: aiohttp.ClientSession,
    tokens: list[str],
    commands: list[dict],
    language_code: str = "",
) -> tuple[int, int]:
    """Apply commands to many bots concurrently. Returns (success, failed)."""
    results = await asyncio.gather(
        *(set_my_commands(session, t, commands, language_code) for t in tokens),
        return_exceptions=True,
    )
    ok = sum(1 for r in results if r is True)
    return ok, len(results) - ok


async def send_rich_message(session: aiohttp.ClientSession, token: str,
                            rich_message: dict, chat_id: int | str | None = None,
                            *, fallback_text: str | None = None, **options) -> dict:
    """Send structured content through the shared transport; return Telegram data.

    A caller may explicitly provide a plain equivalent for old API servers.
    Network errors and flood waits never trigger a second kind of send.
    """
    from services.bot_rich_messages import method_is_unavailable, normalize_rich_message

    if any(key in options for key in ("text", "parse_mode", "entities")):
        raise ValueError("Обычный текст нельзя смешивать с форматированным сообщением")
    if chat_id is None and not options.get("ephemeral_message_parameters"):
        raise ValueError("Укажите чат или параметры временного ответа")
    if fallback_text is not None and (not isinstance(fallback_text, str) or not 1 <= len(fallback_text) <= 4096):
        raise ValueError("Запасной текст должен содержать от 1 до 4096 символов")
    params = dict(options, rich_message=normalize_rich_message(rich_message))
    if chat_id is not None:
        params["chat_id"] = chat_id
    data = await _call(session, token, "sendRichMessage", **params)
    if fallback_text is not None and method_is_unavailable(data):
        # The fallback is supplied by the caller, never derived by dropping
        # media, tables or unsupported structured content.
        fallback_params = {key: value for key, value in params.items() if key != "rich_message"}
        fallback_params["text"] = fallback_text
        data = await _call(session, token, "sendMessage", **fallback_params)
        return {**data, "rich_fallback": True}
    return data


async def edit_rich_message(session: aiohttp.ClientSession, token: str,
                            rich_message: dict, *, chat_id: int | str | None = None,
                            message_id: int | None = None,
                            inline_message_id: str | None = None, **options) -> dict:
    """Edit either a chat message or an inline message without inventing a chat."""
    from services.bot_rich_messages import normalize_rich_message

    if any(key in options for key in ("text", "parse_mode", "entities")):
        raise ValueError("Обычный текст нельзя смешивать с форматированным сообщением")
    if inline_message_id:
        if chat_id is not None or message_id is not None:
            raise ValueError("Укажите один адрес сообщения")
        address = {"inline_message_id": inline_message_id}
    elif chat_id is not None and message_id is not None:
        address = {"chat_id": chat_id, "message_id": message_id}
    else:
        raise ValueError("Укажите адрес сообщения для редактирования")
    return await _call(session, token, "editMessageText",
                       rich_message=normalize_rich_message(rich_message), **address, **options)
