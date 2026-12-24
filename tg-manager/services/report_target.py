"""Общее ядро разрешения цели жалобы/Strike — ОДНО место на весь продукт.

Зачем модуль существует. Разбор цели для жалобы («@username», «t.me/+HASH»,
«joinchat/HASH») раньше жил в ТРЁХ копиях: `reporter_engine` (массовая жалоба),
`account_manager.report_peer_deep_v2` (Strike) и `strike_engine` (проверка
доступности). Копии разъехались: приватные инвайт-ссылки резолвил только Strike,
а массовая жалоба падала на них с «Cannot find any entity» (операция #916).
Чтобы фикс в одном пути автоматически покрывал другой, разрешение цели сведено
сюда, и оба движка зовут этот код.

Инварианты:
  * Приватную группу по инвайт-ссылке нельзя отрепортить, не состоя в ней (у
    превью ChatInvite нет access_hash), поэтому для инвайтов СНАЧАЛА вступаем
    (ImportChatInvite — ответ несёт сам чат), а для уже состоящего аккаунта
    берём чат через CheckChatInvite.
  * Каждый запрос к Telegram — под `asyncio.wait_for` (половинно открытый сокет
    мёртвого прокси не возвращается никогда; храповик
    tests/test_no_unbounded_telegram_request.py).
  * Никаких `isinstance` по телетоновским типам — под заглушкой telethon из
    conftest они не классы; тип ответа различаем по наличию `.chat`.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from telethon.errors import FloodWaitError

from services.account_manager import normalize_telegram_join_ref

log = logging.getLogger(__name__)

# Щедрый потолок: живой Telegram отвечает за секунды, большее — мёртвый сокет.
_RESOLVE_TIMEOUT = 15.0


class ReportTargetUnresolvable(Exception):
    """Цель жалобы невозможно разрешить этим аккаунтом — с понятной причиной.

    Несётся наверх и становится честным ok=False с русским текстом (а не сырым
    английским «Cannot find any entity …»). retryable говорит, имеет ли смысл
    повтор другим/тем же аккаунтом.
    """

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.user_message = message
        self.retryable = retryable


async def resolve_invite_entity(
    client: Any, invite_hash: str, *, timeout: float = _RESOLVE_TIMEOUT
) -> tuple[Any, bool]:
    """Разрешить приватную инвайт-ссылку в сущность чата.

    Возвращает (entity, joined): joined=True, если аккаунт в результате состоит
    в группе (вступил сейчас или уже состоял). Бросает ReportTargetUnresolvable,
    когда отрепортить нельзя (ссылка просрочена/закрыта, или только превью).
    FloodWait пробрасывается наверх — его переждёт вызывающий.
    """
    from telethon.tl.functions.messages import (
        ImportChatInviteRequest,
        CheckChatInviteRequest,
    )

    # 1) Пытаемся вступить — ответ ImportChatInvite несёт сам чат с access_hash.
    try:
        _join = ImportChatInviteRequest(hash=invite_hash)
        # Очередь темпа (вступление — раз в 30 с) выжидаем ДО таймаута: иначе
        # ожидание съедало 12 с и ссылка «не открывалась» по TimeoutError.
        from services.account_manager import pace_turn
        await pace_turn(client, _join)
        res = await asyncio.wait_for(client(_join), timeout=timeout)
        chats = getattr(res, "chats", None)
        if chats:
            entity = chats[0]
            # Обновляем сущность через InputChannel (id+access_hash): голый int-id
            # для супергрупп/каналов без access_hash в Telethon не резолвится.
            try:
                from telethon.tl.types import InputChannel
                ie = InputChannel(entity.id, getattr(entity, "access_hash", 0))
                entity = await asyncio.wait_for(client.get_entity(ie), timeout=timeout)
            except Exception as e:
                log.debug("resolve_invite: refresh from join failed: %s", e)
            return entity, True
    except FloodWaitError:
        raise
    except Exception as exc:
        up = str(exc).upper()
        if "INVITE_HASH_EXPIRED" in up or "INVITE_HASH_INVALID" in up:
            raise ReportTargetUnresolvable(
                "Инвайт-ссылка недействительна или просрочена — жалоба невозможна",
                retryable=False)
        if "INVITE_REQUEST_SENT" in up:
            raise ReportTargetUnresolvable(
                "Группа закрыта и требует одобрения на вступление — жалоба по "
                "ссылке невозможна", retryable=False)
        # Иначе (чаще всего «уже участник») — штатно идём к CheckChatInvite.
        log.debug("resolve_invite: import failed, trying check: %s", exc)

    # 2) Уже состоим или ImportChatInvite не дал чат — берём чат из CheckChatInvite.
    try:
        check = await asyncio.wait_for(
            client(CheckChatInviteRequest(hash=invite_hash)), timeout=timeout)
    except FloodWaitError:
        raise
    except Exception as exc:
        up = str(exc).upper()
        if "INVITE_HASH_EXPIRED" in up or "INVITE_HASH_INVALID" in up:
            raise ReportTargetUnresolvable(
                "Инвайт-ссылка недействительна или просрочена — жалоба невозможна",
                retryable=False)
        raise ReportTargetUnresolvable(
            "Не удалось разобрать инвайт-ссылку этим аккаунтом", retryable=True)

    # ChatInviteAlready/Peek несут .chat; ChatInvite (превью не-участника) — нет.
    # Тип различаем по наличию .chat, НЕ через isinstance (под заглушкой telethon
    # типы — не классы). `already` (нет поля expires) → точно состоим.
    chat = getattr(check, "chat", None)
    if chat is not None:
        already_member = not hasattr(check, "expires")
        return chat, already_member
    raise ReportTargetUnresolvable(
        "Аккаунт не состоит в приватной группе, а вступить по ссылке не удалось — "
        "жалоба по этой группе этим аккаунтом невозможна", retryable=False)


async def resolve_report_target(
    client: Any, target_ref: str, *, timeout: float = _RESOLVE_TIMEOUT,
    full_entity: bool = False
) -> tuple[Any, bool]:
    """Разрешить ЛЮБУЮ цель жалобы в сущность/InputPeer. Единая дверь.

    full_entity=True сохраняет полную сущность для потребителя, проверяющего
    её тип (Channel/User/Chat); остальные клиенты по-прежнему получают InputPeer.
    Возвращает (entity, joined). Для публичной цели joined=False (членство для
    резолва не требуется). Для приватной инвайт-ссылки — через
    resolve_invite_entity. FloodWait пробрасывается наверх.
    """
    ref_kind, ref_value = normalize_telegram_join_ref(target_ref)
    if ref_kind == "invite" and ref_value:
        return await resolve_invite_entity(client, ref_value, timeout=timeout)

    if full_entity:
        return await asyncio.wait_for(client.get_entity(target_ref), timeout=timeout), False

    # Публичная цель: get_input_entity отвечает из кэша без сетевого запроса,
    # когда аккаунт цель уже видел; на промахе — полное get_entity (резолвит
    # по ResolveUsername не виденные раньше @username/ссылки).
    try:
        ent = await asyncio.wait_for(
            client.get_input_entity(target_ref), timeout=timeout)
        return ent, False
    except FloodWaitError:
        raise
    except Exception:
        ent = await asyncio.wait_for(client.get_entity(target_ref), timeout=timeout)
        return ent, False


# ── Выбор повода в опционном потоке messages.report — ОДНО место на продукт ──
#
# Telegram сменил messages.report: вместо готовой причины (reason:ReportReason)
# метод принимает option:bytes и отвечает ReportResult — сервер сам присылает
# СПИСОК поводов (ReportResultChooseOption → [MessageReportOption(text, option)]),
# из которого надо выбрать. Повод жалобы обязан СОВПАДАТЬ с реальным нарушением:
# селектор берёт ТОЛЬКО опцию, которую назвал оператор, либо явное «Другое», но
# НИКОГДА не подменяет её на более тяжёлую категорию (насилие / порнография /
# насилие над детьми), даже если такая опция в списке есть. Подмена на тяжёлую —
# это и была жалоба владельца: «причина должна точно соответствовать нарушению».
#
# Подсказки по тексту опции держим в ОДНОМ месте; два движка (массовая жалоба и
# Strike) зовут один селектор, а не свои копии. Ключи — поводы обоих движков;
# `porn` и `pornography` — один и тот же повод под разными именами. Намеренно без
# пересечений между категориями: у childabuse НЕТ общего «abuse» с violence —
# иначе спам-жалоба цеплялась бы за «Child abuse».
_OTHER_HINTS: tuple[str, ...] = ("other", "другое", "else", "иное", "прочее")
_OPTION_HINTS: dict[str, tuple[str, ...]] = {
    "spam": ("spam", "спам", "unwanted", "advertis", "реклам", "unsolicited",
             "flood"),
    "violence": ("violence", "violent", "насил", "жесток", "harm", "hurt",
                 "threat", "угроз"),
    "porn": ("porn", "sexual", "adult", "порно", "сексу", "18+", "explicit",
             "nudity", "обнаж"),
    "childabuse": ("child", "minor", "children", "дет", "несовершен", "csam",
                   "underage"),
    "csam": ("child", "minor", "children", "дет", "несовершен", "csam",
             "underage"),
    "child_abuse": ("child", "minor", "children", "дет", "несовершен", "csam",
                    "underage"),
    "copyright": ("copyright", "автор", "dmca", "intellectual"),
    "drugs": ("drug", "нарко", "substance", "наркотик", "narcotic"),
    "personal": ("personal", "private", "личн", "privacy", "персональн",
                 "данн"),
    "fake": ("fake", "scam", "fraud", "фейк", "мошен", "impersonat", "phish",
             "обман"),
    "fake_account": ("fake", "scam", "fraud", "фейк", "мошен", "impersonat",
                     "phish", "обман"),
    "other": _OTHER_HINTS,
    "weapons": ("weapon", "оружи", "arms", "firearm", "explosive"),
    "terrorism": ("terror", "extremi", "террор", "экстрем", "incit"),
    "geo": ("geo", "irrelevant", "геогр", "not relevant"),
}
# `pornography` — то же, что `porn` (v2 зовёт повод этим именем).
_OPTION_HINTS["pornography"] = _OPTION_HINTS["porn"]


def _option_bytes(opt: Any) -> bytes | None:
    val = getattr(opt, "option", None)
    return val if val is not None else None


# Самая тяжёлая категория защищена: её опцию («Насилие над детьми» / CSAM) может
# выбрать ТОЛЬКО жалоба childabuse (включая алиас `csam`). Иначе повод с общим
# словом («Child SEXUAL abuse» ловится порно-подсказкой «sexual») молча уходил бы
# под детским поводом — максимально тяжёлым обвинением. Это и есть подмена на
# тяжёлую причину.
_PROTECTED_CATEGORIES: dict[str, tuple[str, ...]] = {
    "childabuse": _OPTION_HINTS["childabuse"],
}


def _normalize_reason(reason_key: str) -> str:
    key = (reason_key or "").strip().lower()
    if key == "csam":
        return "childabuse"
    if key == "child_abuse":
        return "childabuse"
    if key == "fake_account":
        return "fake"
    return key


def _protected_mismatch(text: str, reason_key: str) -> bool:
    """Текст опции принадлежит защищённой категории, а повод — другой."""
    reason_key = _normalize_reason(reason_key)
    for cat, cat_hints in _PROTECTED_CATEGORIES.items():
        if reason_key != cat and any(h in text for h in cat_hints):
            return True
    return False


def select_report_option(options: list, reason_key: str) -> bytes | None:
    """Вернуть `option`-байты опции, ТОЧНО соответствующей реальному поводу.

    Порядок: (1) опция, чей текст совпал с поводом оператора; (2) если своей нет —
    явная опция «Другое/Other»; (3) иначе None — жалоба НЕ отправляется под чужой
    (тем более более тяжёлой) причиной. Никакого «берём первую попавшуюся» и
    никакого перебора всех опций подряд: это и есть подмена причины. Опцию самой
    тяжёлой категории (детский контент) выбирает только профильный повод.
    """
    reason_key = _normalize_reason(reason_key)
    hints = _OPTION_HINTS.get(reason_key, ())
    if hints:
        for opt in options:
            text = (getattr(opt, "text", "") or "").lower()
            if _protected_mismatch(text, reason_key):
                continue
            if any(h in text for h in hints):
                val = _option_bytes(opt)
                if val is not None:
                    return val
    # Честный общий повод, если точного нет среди предложенных вариантов.
    if reason_key != "other":
        for opt in options:
            text = (getattr(opt, "text", "") or "").lower()
            if _protected_mismatch(text, reason_key):
                continue
            if any(h in text for h in _OTHER_HINTS):
                val = _option_bytes(opt)
                if val is not None:
                    return val
    return None


async def submit_message_report(
    client: Any,
    request_cls: Any,
    peer: Any,
    msg_ids: list[int],
    reason_key: str,
    comment: str = "",
    *,
    timeout: float = _RESOLVE_TIMEOUT,
    pre_sleep: Any = None,
) -> bool:
    """Отправить жалобу на сообщения через опционный поток `messages.report`.

    Строго по реальному поводу: первый вызов с пустой опцией получает список
    вариантов, на каждом шаге выбора берём ТОЛЬКО совпадающий с нарушением (или
    честное «Другое») и идём по нему вглубь — БЕЗ перебора всех вариантов подряд,
    которым жалоба уходила под той причиной, что примет Telegram, а не под той,
    что есть на самом деле. Нет честной опции → возвращаем False (жалоба не
    отправлена), а не подменяем причину.

    Тип ответа различаем по полям (`options` / `option`), а НЕ через isinstance:
    под заглушкой telethon из conftest телетоновские типы — не классы.
    FloodWaitError пробрасывается наверх — его обрабатывает вызывающий.
    """
    async def _step(option: bytes, depth: int) -> bool:
        if depth > 5:
            return False
        result = await asyncio.wait_for(
            client(request_cls(
                peer=peer, id=msg_ids, option=option,
                message=comment if depth > 0 else "")),
            timeout=timeout)
        # ReportResultChooseOption несёт .options → выбрать совпадающий повод.
        opts = getattr(result, "options", None)
        if opts is not None:
            chosen = select_report_option(list(opts), reason_key)
            if chosen is None:
                return False
            if pre_sleep is not None:
                await pre_sleep()
            return await _step(chosen, depth + 1)
        # ReportResultAddComment несёт .option → дослать с комментарием.
        add_option = getattr(result, "option", None)
        if add_option is not None:
            final = await asyncio.wait_for(
                client(request_cls(
                    peer=peer, id=msg_ids, option=add_option, message=comment)),
                timeout=timeout)
            return (getattr(final, "options", None) is None
                    and getattr(final, "option", None) is None)
        # ReportResultReported (без полей) → жалоба принята.
        return True

    return await _step(b"", 0)
