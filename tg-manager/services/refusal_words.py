"""«Не пишите мне» в переписке: заметить просьбу, а не ждать, что её прочтут.

ЧТО БЫЛО. Реестр отказов (``services/contact_opt_out``) подключён
по-настоящему: кто в нём, тому ни одна будущая рассылка не уйдёт. Но
наполняется он ЯВНЫМ тапом оператора, а сама просьба приходит текстом в ЛС, в
очереди из сотен разговоров. Не прочитали — человек получит следующую рассылку,
и это худшая цена из всех: жалоба на спам, бан аккаунта флота и потерянное
доверие.

КАК ТЕПЕРЬ. Входящий текст проверяется на явную просьбу больше не писать, и
переписка говорит об этом вслух рядом с кнопкой реестра. АВТОМАТИЧЕСКИ в
реестр не пишем: «стоп» бывает шуткой, цитатой и половиной фразы, а снять
человека с рассылок по ошибке — потерять покупателя. Решает тап оператора, как
и раньше; продукт лишь перестаёт молчать.

ЧЕСТНОСТЬ МЕРЫ. Берём только недвусмысленные просьбы и только там, где они
читаются как просьба: короткое сообщение целиком («стоп», «отписаться») или
прямая фраза («не пишите мне больше», «удалите мой номер»). «Не интересует»,
«дорого», «потом» — это НЕ отказ от переписки, и к отказам мы их не относим:
ложная метка здесь стоит дороже пропущенной.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

# Прямые просьбы: ищем вхождением в тексте любой длины. Каждая фраза сама по
# себе не значит ничего другого.
PHRASES: tuple[str, ...] = (
    "не пишите мне",
    "не пиши мне",
    "не пишите больше",
    "не пиши больше",
    "больше не пишите",
    "больше не пиши",
    "прекратите писать",
    "перестаньте писать",
    "не надо мне писать",
    "не нужно мне писать",
    "отпишите меня",
    "отписаться от рассылки",
    "удалите мой номер",
    "удалите меня из рассылки",
    "исключите меня из рассылки",
    "не присылайте мне",
    "не рассылайте мне",
    "stop writing",
    "unsubscribe me",
)

# Короткие слова-отказы: считаются просьбой, только если из них состоит ВСЁ
# сообщение. «Стоп» внутри фразы («стоп, а сколько стоит?») — не отказ.
LONE_WORDS: tuple[str, ...] = (
    "стоп", "стоп рассылка", "отписка", "отписаться", "отпишите",
    "не пишите", "не пиши", "не писать", "спам",
    "stop", "unsubscribe",
)


def normalize(text: str | None) -> str:
    """Текст к сравнимому виду. ЧИСТАЯ.

    Регистр, «ё», знаки препинания и повторные пробелы к просьбе отношения не
    имеют: «СТОП!!!», «стоп.» и «Стоп» — одно и то же.
    """
    s = (text or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def looks_like_refusal(text: str | None) -> bool:
    """Это явная просьба больше не писать? ЧИСТАЯ.

    False на всём, в чём есть сомнение: метка на экране обвиняет продукт в
    спаме, и обвинять его зря — хуже, чем промолчать.
    """
    s = normalize(text)
    if not s:
        return False
    if s in LONE_WORDS:
        return True
    return any(p in s for p in (normalize(x) for x in PHRASES))


def found_in(messages) -> dict | None:
    """Последняя входящая просьба в ленте разговора. ЧИСТАЯ.

    None — просьбы нет. Иначе {"text": …, "at": …}: экран показывает САМУ
    фразу, потому что решение принимает человек, а не мерка.

    Берётся последняя по порядку ленты (старые сверху): если человек сначала
    просил не писать, а потом сам вернулся с вопросом, более свежая просьба
    всё равно его, а не наша догадка.
    """
    out = None
    for m in messages or []:
        if (m or {}).get("direction") != "in":
            continue
        if looks_like_refusal((m or {}).get("text")):
            out = {"text": (m.get("text") or "")[:200], "at": m.get("at")}
    return out


def note(found: dict | None, opted_out: bool) -> str:
    """Что сказать владельцу про найденную просьбу. ЧИСТАЯ, по-русски."""
    if not found:
        return ""
    if opted_out:
        return ("Человек просил больше не писать — он уже в реестре отказов, "
                "рассылки к нему не пойдут.")
    return ("Похоже, человек просит больше не писать. Пока его нет в реестре "
            "отказов, следующая рассылка уйдёт ему снова — внесите его кнопкой "
            "ниже. Отвечать на само сообщение это не мешает.")


async def mark_threads(pool, owner_id: int, threads) -> None:
    """Проставить строкам списка «просит не писать». Меняет threads на месте.

    В переписке просьбу уже видно, но открывают её не всегда: очередь
    разбирают по списку, и отказ в ней ничем не отличался от вопроса о цене.
    Метка ставится по ПОСЛЕДНЕЙ реплике строки (``last_text``) — тому самому
    тексту, который список и показывает, так что метка никогда не расходится
    с видимым.

    Кто уже в реестре, тому метка не нужна: там своя, спокойная («🚫 в реестре»).
    Сбой чтения реестра список не роняет — метку тогда просто не ставим, чтобы
    не кричать про уже отмеченных.
    """
    rows = [t for t in (threads or []) if looks_like_refusal((t or {}).get("last_text"))]
    if not rows:
        return
    try:
        from services import contact_opt_out as _coo
        quiet = await _coo.load_opted_out(pool, int(owner_id), strict=True)
        keys = {_coo.compare_key(x) for x in quiet}
    except Exception:
        log.warning("refusal_words: реестр «не писать» не прочитан", exc_info=True)
        return
    for t in rows:
        pid = int(t.get("peer_user_id") or 0)
        if pid and _coo.compare_key(str(pid)) in keys:
            t["opted_out"] = True
        else:
            t["refusal"] = True


# Сколько получателей просматриваем перед запуском. Предпросмотр нажимают и
# ждут ответа, поэтому ищем по первым MAX_SCAN адресатам, а не по всей базе; о
# том, что список осмотрен не целиком, предпросмотр говорит вслух.
MAX_SCAN = 2000
SCAN_DAYS = 180

_PEERS_SQL = f"""
SELECT peer_user_id, text_enc, NULL::text AS text_plain FROM (
    SELECT DISTINCT ON (m.peer_user_id) m.peer_user_id, m.text_enc, m.msg_date
      FROM inbox_messages m
     WHERE m.owner_id = $1 AND m.peer_user_id = ANY($2::bigint[])
       AND m.msg_date > now() - INTERVAL '{SCAN_DAYS} days'
     ORDER BY m.peer_user_id, m.msg_date DESC) f
UNION ALL
SELECT chat_id AS peer_user_id, text_enc, NULL::text AS text_plain FROM (
    SELECT DISTINCT ON (v.chat_id) v.chat_id, v.text_enc,
           COALESCE(v.msg_date, v.created_at) AS at
      FROM vault_messages v
     WHERE v.owner_id = $1 AND v.chat_id = ANY($2::bigint[])
       AND NOT v.is_deleted AND v.direction = 'in'
       AND COALESCE(v.msg_date, v.created_at) > now() - INTERVAL '{SCAN_DAYS} days'
     ORDER BY v.chat_id, COALESCE(v.msg_date, v.created_at) DESC) t
UNION ALL
-- Релей бота. Без этой ветки проверка была слабее всего там, где нужнее
-- всего: аудитория «подписчики бота» пишет именно релею, и просьбу от
-- такого человека мы бы не увидели вовсе. Текст релея лежит открытым.
SELECT user_id AS peer_user_id, NULL::text AS text_enc, text_plain FROM (
    SELECT DISTINCT ON (s.user_id) s.user_id, m.text AS text_plain,
           m.created_at AS at
      FROM relay_messages m
      JOIN relay_sessions s ON s.id = m.session_id
      JOIN managed_bots b ON b.bot_id = s.bot_id AND b.added_by = $1
     WHERE s.user_id = ANY($2::bigint[]) AND m.direction = 'in'
       AND m.created_at > now() - INTERVAL '{SCAN_DAYS} days'
     ORDER BY s.user_id, m.created_at DESC) r
"""


async def among_peers(pool, owner_id: int, peer_ids) -> dict | None:
    """Кто из этих людей уже просил больше не писать. None — проверить не вышло.

    Смотрим последнюю реплику человека в переписке аккаунтов, в Хранилище и в
    релее бота. Диалоги бота-продавца сюда НЕ входят: их история лежит одним
    JSON-полем, и доставать из него последнюю реплику запросом по массиву
    получателей — другая работа; там просьбу ловит сам автоответчик
    (стоп-слово и отписка — его сигналы).

    Возвращает {"ids": [...], "scanned": N, "whole": bool}: кого нашли, сколько
    адресатов осмотрели и целиком ли список. Реестр отказов здесь НЕ читаем:
    кто в нём, того движок отсечёт сам, и предпросмотр считает их отдельной
    строкой — задача этой мерки ровно в том, чтобы назвать остальных.

    None, а не пустой список, при любом сбое: «никто не просил» — это
    обещание, и выдавать за него непрочитанную базу нельзя.
    """
    ids = []
    for x in peer_ids or ():
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n > 0:
            ids.append(n)
    if not ids:
        return {"ids": [], "scanned": 0, "whole": True}
    whole = len(ids) <= MAX_SCAN
    ids = ids[:MAX_SCAN]
    try:
        rows = await pool.fetch(_PEERS_SQL, int(owner_id), ids)
    except Exception:
        log.exception("refusal_words.among_peers owner=%s", owner_id)
        return None
    from services.unified_inbox import _decrypt
    found = []
    for r in rows or []:
        row = dict(r)
        # Текст приходит из разных хранилищ: переписка аккаунтов и Хранилище
        # лежат зашифрованными, релей — открытым. Прогнать открытый текст
        # через расшифровку значит потерять его совсем.
        said = row.get("text_plain") or _decrypt(row.get("text_enc"))
        if looks_like_refusal(said):
            pid = int(row.get("peer_user_id") or 0)
            if pid and pid not in found:
                found.append(pid)
    return {"ids": found, "scanned": len(ids), "whole": whole}


def warning(found: dict | None) -> str:
    """Строка предупреждения для предпросмотра запуска. ЧИСТАЯ, по-русски."""
    if found is None:
        return ("Проверить, не просил ли кто-то из получателей больше не "
                "писать, не удалось.")
    n = len(found.get("ids") or ())
    if not n:
        return ""
    tail = "" if found.get("whole") else (
        f" Осмотрены первые {found.get('scanned') or 0} адресатов, "
        "остальных эта проверка не касалась.")
    return (f"Похоже, {n} из получателей уже просили больше не писать, и в "
            "реестре отказов их нет. Рассылка к ним пойдёт." + tail)
