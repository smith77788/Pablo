"""Легитимная жалоба по почте — ОДНА достоверная жалоба со своего ящика.

Это НЕ флот и НЕ координированная рассылка. Один оператор → один его собственный
подключённый почтовый ящик (strike_email_accounts, OAuth/SMTP его же почты) → одно
письмо в официальный abuse-адрес платформы, с доказательствами как МЕТАДАННЫМИ
(ссылки на сообщения, message_id, время обнаружения, категория, контекст).

ЖЁСТКАЯ ГРАНИЦА. Сам запрещённый материал модуль НИКОГДА не скачивает, не хранит
и не вкладывает в письмо — только ССЫЛКИ на него. Попытка передать сам контент
(data:-URI, вложенный base64-блоб) отклоняется валидатором.

ЧЕСТНЫЕ СТАТУСЫ. draft / validated / sent / send_failed / no_mailbox. «Отправлено»
≠ «платформа удалила ресурс»: решение принимает модерация, модуль этого не знает и
за факт не выдаёт. Для CSAM отдельно подсказываем эскалацию в NCMEC/IWF — это
органы, которые реально запускают удаление и расследование.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets as _secrets
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

log = logging.getLogger(__name__)

# ── Категории нарушений (ЕДИНЫЙ закрытый список для обоих векторов) ───────────
# Один источник правды для модуля Жалоб: категория сразу задаёт и email-письмо
# (subject/escalate/получатель), и повод in-app жалобы флотом.
#   tg_reason — ключ reporter_engine.REPORT_REASONS: повод MTProto-жалобы, который
#               подадут выбранные аккаунты флота по этой же категории.
#   escalate  — внеплатформенные органы (веб-формы), которые реально действуют;
#               их оператор подаёт сам (мы не вкладываем сам материал).
CATEGORIES: dict[str, dict] = {
    "csam": {
        "label": "Насилие над детьми (CSAM)",
        "subject": "Report: child sexual abuse material (CSAM)",
        "tg_reason": "childabuse",
        "escalate": ["NCMEC CyberTipline — report.cybertip.org",
                     "IWF — report.iwf.org.uk"],
    },
    "terrorism": {
        "label": "Терроризм / призывы к насилию",
        "subject": "Report: terrorism / incitement to violence",
        "tg_reason": "violence",
        "escalate": [],
    },
    "scam": {
        "label": "Мошенничество / обман",
        "subject": "Report: fraud / scam",
        "tg_reason": "fake",
        "escalate": [],
    },
    "drugs": {
        "label": "Продажа запрещённых веществ",
        "subject": "Report: sale of illegal substances",
        "tg_reason": "drugs",
        "escalate": [],
    },
    "porn": {
        "label": "Порнография (18+)",
        "subject": "Report: pornography",
        "tg_reason": "porn",
        "escalate": [],
    },
    "copyright": {
        "label": "Нарушение авторских прав (правообладатель)",
        "subject": "Copyright infringement report",
        "tg_reason": "other",
        "escalate": [],
    },
    "privacy": {
        "label": "Нарушение приватности / персональные данные",
        "subject": "Privacy violation report",
        "tg_reason": "personal",
        "escalate": [],
    },
    "intimate": {
        "label": "Интимные материалы без согласия",
        "subject": "Non-consensual intimate imagery report",
        "tg_reason": "porn",
        "escalate": [],
    },
    "spam": {
        "label": "Спам / массовая рассылка",
        "subject": "Report: spam / unsolicited bulk messaging",
        "tg_reason": "spam",
        "escalate": [],
    },
    "other": {
        "label": "Другое нарушение правил Telegram",
        "subject": "Report: Telegram Terms of Service violation",
        "tg_reason": "other",
        "escalate": [],
    },
}

# Повод MTProto-жалобы по умолчанию, если у категории нет своего (или она чужая).
_DEFAULT_TG_REASON = "other"


def tg_reason_for(category: str) -> str:
    """Повод in-app жалобы флотом по категории (ключ reporter_engine.REPORT_REASONS)."""
    return str(CATEGORIES.get(category, {}).get("tg_reason") or _DEFAULT_TG_REASON)


# Обратный маппинг: tg_reason → категория журнала. Не «самая тяжёлая», а
# точная: violence НЕ становится «terrorism», porn не становится «intimate».
_TG_REASON_TO_CATEGORY: dict[str, str] = {
    "childabuse": "csam",
    "csam": "csam",
    "child_abuse": "csam",
    "fake": "scam",
    "fake_account": "scam",
    "drugs": "drugs",
    "porn": "porn",
    "pornography": "porn",
    "personal": "privacy",
    "spam": "spam",
}


def category_for_tg_reason(reason: str) -> str:
    """Категория дела в журнале по ключу MTProto-повода (без подмены на тяжёлую)."""
    key = str(reason or "").strip().lower()
    return _TG_REASON_TO_CATEGORY.get(key, "other")

_MAX_EVIDENCE = 30
_MAX_CONTEXT = 4000
_MIN_CONTEXT = 20

# Признак ССЫЛКИ/идентификатора, а не самого материала.
_LINK_RE = re.compile(r"(https?://|t\.me/|@[\w\d_]{3,}|#?\d{5,})", re.I)
# Признак попытки передать САМ контент — отклоняем.
_MATERIAL_RE = re.compile(r"(data:|base64,|;base64|\.(jpg|jpeg|png|mp4|webm|gif)\b)", re.I)


def categories_public() -> list[dict]:
    """Список категорий для UI: [{key, label, tg_reason, recipient, escalate}].

    tg_reason отдаётся, чтобы единый модуль Жалоб одной категорией подал и
    письмо (email-вектор), и in-app жалобу флотом (reporter_engine).

    recipient и escalate — чтобы экран НЕ выдумывал ни адрес ручной подачи,
    ни внеплатформенные органы: для CSAM это NCMEC и IWF, и в мини-аппе их
    не было видно вовсе, хотя в боте черновик их называет. Адрес, которого
    нет для категории, — это None, а не пустая строка «как будто есть».
    """
    from services.report_channels import email_recipient
    out = []
    for k, v in CATEGORIES.items():
        try:
            recipient = email_recipient(k)
        except ValueError:
            recipient = None
        out.append({"key": k, "label": v["label"],
                    "tg_reason": v.get("tg_reason", _DEFAULT_TG_REASON),
                    "recipient": recipient,
                    "escalate": list(v.get("escalate") or [])})
    return out


def recipients_for(category: str) -> list[str]:
    from services.report_channels import email_recipient
    return [email_recipient(category)]


def escalation_for(category: str) -> list[str]:
    """Внеплатформенные органы (веб-формы), куда жалобу подаёт сам оператор."""
    return list(CATEGORIES.get(category, {}).get("escalate", []))


def _is_evidence_ref(s: str) -> bool:
    """Строка — это ССЫЛКА/ID на нарушение, а не вложенный материал."""
    s = (s or "").strip()
    if not s or len(s) > 500:
        return False
    if _MATERIAL_RE.search(s):
        return False  # попытка передать сам контент — не метаданные
    return bool(_LINK_RE.search(s))


def _norm_target(raw: str) -> str:
    """Нормализовать цель (@username / t.me / id). Переиспуем парсер репортера."""
    try:
        from services.reporter_engine import parse_target_ref
        t = parse_target_ref(raw)
        if t:
            return t
    except Exception:
        pass
    return (raw or "").strip()


def validate_report(data: Any) -> tuple[Optional[dict], list[str]]:
    """Проверить обращение. Возвращает (чистое|None, ошибки по-русски).

    Доказательства — только ссылки/ID (метаданные). Сам материал отклоняется.
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return None, ["Ожидался объект с полями обращения"]

    target = _norm_target(str(data.get("target") or ""))
    if not target:
        errors.append("Укажите цель: @username, ссылку t.me/… или ID")

    category = str(data.get("category") or "").strip().lower()
    if category not in CATEGORIES:
        errors.append("Категория нарушения не из списка")

    raw_ev = data.get("evidence") or []
    if isinstance(raw_ev, str):
        raw_ev = [x for x in re.split(r"[\n,; ]+", raw_ev) if x.strip()]
    if not isinstance(raw_ev, list):
        raw_ev = []
    # Единая проверка связки «цель ↔ доказательства ↔ материал» (services.report_case).
    from services import report_case as _rc
    ev_check = _rc.check_evidence(target or (str(data.get("target") or "")), category,
                                  [str(x or "") for x in raw_ev])
    evidence = list(ev_check.refs)
    errors.extend(ev_check.errors)
    if not evidence and not ev_check.errors:
        errors.append("Нужна хотя бы одна проверяемая ССЫЛКА или ID на нарушение")

    context = " ".join(str(data.get("context") or "").split())
    if len(context) < _MIN_CONTEXT:
        errors.append(f"Опишите нарушение словами (не меньше {_MIN_CONTEXT} символов)")
    context = context[:_MAX_CONTEXT]
    from services.report_channels import email_recipient
    recipient_key = str(data.get('recipient_key') or '').strip() or None
    try:
        email_recipient(category, recipient_key)
    except ValueError as exc:
        errors.append(str(exc))

    if errors:
        return None, errors
    return {
        "target": target,
        "category": category,
        "evidence": evidence,
        "context": context,
        "recipient_key": recipient_key,
        "evidence_warnings": list(ev_check.warnings),
    }, []


def compose_email(report: dict, *, ref_id: str, now: Optional[datetime] = None) -> tuple[str, str]:
    """Собрать письмо-обращение (subject, body). Только факты и ссылки, без материала."""
    now = now or datetime.now(timezone.utc)
    cat = CATEGORIES.get(report["category"], CATEGORIES["other"])
    subject = f"{cat['subject']} — {report['target']} [ref {ref_id}]"
    lines = [
        "Dear Telegram Moderation,",
        "",
        "We report the following resource for a suspected Terms of Service / "
        "legal violation and ask you to review it. The decision to restrict or "
        "remove the resource is yours; this is a report with evidence, not a demand.",
        "",
        f"Target: {report['target']}",
        f"Category: {cat['subject']}",
        f"Detected (UTC): {now.strftime('%Y-%m-%d %H:%M')}",
        "",
        "Evidence (links / message IDs — the material itself is NOT attached):",
    ]
    for i, ref in enumerate(report["evidence"], 1):
        lines.append(f"  {i}. {ref}")
    lines += [
        "",
        "Context / description of the violation:",
        report["context"],
        "",
        f"Reference: {ref_id}",
        "",
        "Submitted by the resource operator via their own mailbox. "
        "We have not downloaded, stored or attached any of the reported material.",
    ]
    if report["category"] == "csam":
        lines += [
            "",
            "This report concerns suspected child sexual abuse material. It is also "
            "being escalated to NCMEC (report.cybertip.org) and IWF (report.iwf.org.uk). "
            "Telegram has obligations under 18 U.S.C. § 2258A to report CSAM to NCMEC.",
        ]
    return subject, "\n".join(lines)


# ── Отправка (ОДНО письмо с ОДНОГО ящика оператора) ──────────────────────────

SendFn = Callable[[dict, list[str], str, str], Awaitable[tuple[bool, str]]]


async def _primary_mailbox(pool, owner_id: int, mailbox_id: int | None = None) -> Optional[dict]:
    """Первый активный подключённый ящик оператора (наименее недавно использованный)."""
    try:
        row = await pool.fetchrow(
            "SELECT id, email, smtp_host, smtp_port, smtp_pass, "
            "COALESCE(auth_type,'password') AS auth_type, oauth_provider, "
            "oauth_refresh_token, oauth_access_token, oauth_expires_at "
            "FROM strike_email_accounts WHERE owner_id=$1 AND is_active=TRUE "
            + ("AND id=$2 " if mailbox_id is not None else "")
            + "ORDER BY last_used_at ASC NULLS FIRST LIMIT 1",
            *([int(owner_id), mailbox_id] if mailbox_id is not None else [int(owner_id)]))
    except Exception:
        log.debug("abuse_report._primary_mailbox failed owner=%s", owner_id, exc_info=True)
        return None
    return dict(row) if row else None


async def _default_send(pool, mailbox: dict, recipients: list[str], subject: str,
                        body: str) -> tuple[bool, str]:
    """Отправить ОДНО письмо со своего ящика. Переиспуем нейтральный SMTP-примитив.

    Нейтральные части (расшифровка секрета ящика, SMTP+XOAUTH2) берём из уже
    существующего примитива — своего кода для отправки не плодим.
    """
    try:
        from services.strike_engine import _email_secret_for_account, _send_email
        from services.token_vault import decrypt_token
        mailbox = dict(mailbox)
        if (mailbox.get('auth_type') or 'password') != 'oauth':
            secret = decrypt_token(mailbox.get('smtp_pass') or '')
            if not secret or secret.startswith('ENC:'):
                return False, 'Не удалось прочитать пароль ящика. Переподключите почту.'
            mailbox['smtp_pass'] = secret
        secret, auth_type = await _email_secret_for_account(pool, mailbox)
        ok, err = await _send_email(
            mailbox["smtp_host"], mailbox["smtp_port"], mailbox["email"], secret,
            mailbox["email"], ", ".join(recipients), subject, body, auth_type=auth_type)
        return bool(ok), str(err or "")
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:160]


async def _ensure_card(target: str, card: dict | None) -> dict:
    """Публичная карточка t.me для письма (имя, описание, аватар-иллюстрация).

    Mini App не присылает `card` — раньше письмо уходило без аватара и с
    «карточка не получена». Тянем сами, fail-soft: жалоба без карточки валидна.
    """
    if isinstance(card, dict) and card.get("fetched"):
        return card
    t = (target or "").strip()
    if not t:
        return card if isinstance(card, dict) else {}
    try:
        from services.tg_card import fetch_tg_card
        url = t if t.startswith("http") else f"https://t.me/{t.lstrip('@')}"
        fetched = await fetch_tg_card(url)
        if isinstance(card, dict) and card:
            merged = dict(fetched)
            merged.update({k: v for k, v in card.items() if v})
            return merged
        return fetched
    except Exception:
        return card if isinstance(card, dict) else {}


def compose_legal_letters(
    report: dict,
    card: dict | None = None,
    *,
    ref_id: str,
    rights_holder: str = "",
    sender_email: str = "",
    sender_name: str = "",
    now: Optional[datetime] = None,
) -> list[tuple[list[str], str, str]]:
    """Два юридических письма: Telegram (DSA/abuse) и правообладатель.

    card — публичная карточка t.me (services.tg_card). Тексты — только факты
    и ссылки; сам материал не вкладываем (аватар — иллюстрация профиля).
    """
    now = now or datetime.now(timezone.utc)
    cat = CATEGORIES.get(report["category"], CATEGORIES["other"])
    target = report.get("target") or ""
    username = ""
    if card and card.get("username"):
        username = f"@{card['username']}"
    elif target:
        username = target
    card_lines = []
    try:
        from services import tg_card
        card_lines = tg_card.card_summary_lines(card or {})
    except Exception:
        card_lines = [f"Target: {target}"]
    ev = "\n".join(f"  {i}. {ref}" for i, ref in enumerate(report.get("evidence") or [], 1))
    who = sender_name or "Resource operator"
    mail = sender_email or "operator@localhost"

    tg_subject = (
        f"Notice of Illegal Content / Impersonation (DSA Art. 16): {username} "
        f"[{ref_id}]"
    )
    tg_body = "\n".join([
        "Dear Telegram Trust & Safety / DSA Compliance Team,",
        "",
        "Pursuant to Article 16 of Regulation (EU) 2022/2065 (Digital Services Act) "
        "and Telegram’s Terms of Service, I submit this notice of a public resource "
        "that appears to violate the rules. The decision to restrict or remove it "
        "is yours; this is a report with evidence, not a demand.",
        "",
        "1. Identification of the resource:",
        *["   " + ln for ln in card_lines],
        "",
        f"2. Category (operator): {cat['subject']}",
        "",
        "3. Evidence (links / message IDs — the reported material itself is NOT attached):",
        ev,
        "",
        "4. Context:",
        report.get("context") or "",
        "",
        f"5. Statement of good faith: the information in this notice is accurate to "
        f"the best of my knowledge (ref {ref_id}).",
        "",
        "The profile avatar from the public t.me card is attached as illustration, "
        "not as the reported material.",
        "",
        f"Sincerely,",
        who,
        mail,
    ])

    letters: list[tuple[list[str], str, str]] = [(
        # abuse@ — общая дверь Trust & Safety; dsa.telegram@edsr.eu —
        # представитель ЕС по DSA (Article 16). Оба адреса из рабочего
        # сценария оператора: одно письмо, два компетентных получателя.
        ["abuse@telegram.org", "dsa.telegram@edsr.eu"],
        tg_subject,
        tg_body,
    )]

    if rights_holder:
        rh_subject = (
            f"Brand Impersonation / Unauthorized use on Telegram: {username} "
            f"[{ref_id}]"
        )
        rh_body = "\n".join([
            "Dear Brand Protection / Trust & Safety Team,",
            "",
            "I am reporting a public Telegram resource that appears to impersonate "
            "a protected brand and/or sell unauthorized services. I am sharing this "
            "so you can submit an official takedown via the appropriate channel "
            "(e.g. dmca@telegram.org / @notoscam).",
            "",
            "1. Resource:",
            *["   " + ln for ln in card_lines],
            "",
            f"2. Category (operator): {cat['subject']}",
            "",
            "3. Evidence (links — material not attached):",
            ev,
            "",
            "4. Context:",
            report.get("context") or "",
            "",
            "Best regards,",
            who,
            mail,
        ])
        letters.append(([rights_holder.strip()], rh_subject, rh_body))
    return letters


async def _send_mail_with_image(
    pool, mailbox: dict, recipients: list[str], subject: str, body: str,
    image: bytes | None = None, filename: str = "profile_avatar.jpg",
) -> tuple[bool, str]:
    """SMTP-письмо с необязательной картинкой (аватар публичной карточки)."""
    try:
        from services.strike_engine import _email_secret_for_account
        from services.token_vault import decrypt_token
        mailbox = dict(mailbox)
        if (mailbox.get('auth_type') or 'password') != 'oauth':
            secret = decrypt_token(mailbox.get('smtp_pass') or '')
            if not secret or secret.startswith('ENC:'):
                return False, 'Не удалось прочитать пароль ящика. Переподключите почту.'
            mailbox['smtp_pass'] = secret
        secret, auth_type = await _email_secret_for_account(pool, mailbox)
        ok, err = await asyncio.to_thread(
            _smtp_send_image_sync,
            mailbox["smtp_host"], mailbox["smtp_port"], mailbox["email"], secret,
            mailbox["email"], ", ".join(recipients), subject, body, auth_type,
            image, filename,
        )
        return bool(ok), str(err or "")
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:160]


def _image_subtype(image: bytes) -> str:
    """MIME-подтип картинки по магии байтов.

    `MIMEImage` без `_subtype` зовёт `imghdr` и на многих JPEG/PNG (и на всех
    «обрубленных» байтах аватара) бросает `Could not guess image MIME subtype` —
    вложение тихо не прикреплялось.
    """
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if image.startswith(b"GIF8"):
        return "gif"
    if image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        return "webp"
    return "jpeg"


def _smtp_send_image_sync(
    host, port, user, secret, from_addr, to_addr, subject, body, auth_type,
    image: bytes | None, filename: str,
) -> tuple[bool, str]:
    import smtplib
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    msg = MIMEMultipart()
    msg["From"] = from_addr
    msg["To"] = to_addr if isinstance(to_addr, str) else ", ".join(to_addr)
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))
    if image:
        try:
            img = MIMEImage(image, _subtype=_image_subtype(image))
            img.add_header("Content-Disposition", "attachment", filename=filename)
            msg.attach(img)
        except Exception:
            # Иллюстрация: письмо без неё уходит, отказ SMTP — нет.
            pass
    port = int(port or 465)
    # ОДИН конверт на оба auth_type. Раньше oauth уходил в `_smtp_send_sync`
    # с голым body: MIME с аватаром собирался и выбрасывался, и правообладатель
    # получал письмо без иллюстрации профиля (та же болезнь, что и у password-
    # ветки с mail.login вместо общего `_smtp_auth`).
    from services.strike_engine import _smtp_auth
    recipients = [to_addr] if isinstance(to_addr, str) else list(to_addr)
    if port == 465:
        srv = smtplib.SMTP_SSL(host, port)
    else:
        srv = smtplib.SMTP(host, port)
        try:
            srv.starttls()
        except Exception:
            pass
    with srv:
        _smtp_auth(srv, user, secret, auth_type)
        srv.sendmail(from_addr, recipients, msg.as_string())
    return True, ""



def _ref_id() -> str:
    return "AR-" + _secrets.token_hex(4).upper()


def _with_label(payload: dict) -> dict:
    """В каждом исходе — status_label из report_case (без утверждений о модерации)."""
    from services import report_case as _rc
    st = str(payload.get("status") or "")
    key = _rc.SUBMITTED if st in ("sent", "submitted") else st
    payload.setdefault("status_label", _rc.ui_status(key))
    payload.setdefault("moderation_outcome", None)
    return payload


async def send_report(pool, owner_id: int, data: Any, *,
                      send_fn: Optional[SendFn] = None,
                      now: Optional[datetime] = None,
                      check_duplicate: bool = True) -> dict:
    """Проверить и отправить ОДНУ жалобу со своего ящика. Честный статус.

    Статусы: invalid | no_mailbox | sent | send_failed. «sent» — письмо ушло, это
    НЕ «ресурс заблокирован». Любой исход пишется в журнал abuse_reports.
    `check_duplicate=False` — для многоящиковой отправки: дедуп один на пакет,
    иначе письма со 2-го ящика молча считаются повтором первого.
    """
    now = now or datetime.now(timezone.utc)
    clean, errors = validate_report(data)
    if errors:
        return _with_label({"status": "invalid", "errors": errors})

    ref_id = _ref_id()
    raw_mailbox_id = data.get('mailbox_id')
    try:
        mailbox_id = int(raw_mailbox_id) if raw_mailbox_id is not None else None
        if mailbox_id is not None and not 0 < mailbox_id < 2**63:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        return _with_label({'status': 'invalid', 'errors': ['Неверный почтовый ящик']})
    mailbox = await _primary_mailbox(pool, owner_id, mailbox_id)
    from services.report_channels import email_recipient
    recipients = [email_recipient(clean['category'], clean.get('recipient_key'))]
    escalation = escalation_for(clean["category"])

    # Дедуп: то же дело (цель + ссылки) уже уходило — не шлём второй раз молча.
    # В многоящиковом пакете проверка одна на весь пакет (см. send_report_multi).
    if check_duplicate:
        dup = await find_recent_duplicate(pool, owner_id, clean)
        if dup:
            return _with_label({"status": "needs_review", "ref_id": dup.get("ref_id"),
                    "recipients": recipients, "escalation": escalation,
                    "duplicate_of": dup,
                    "message": "Похожее обращение уже отправлялось "
                               f"({dup.get('ref_id')}, {dup.get('created_at')}). "
                               "Повторная отправка не увеличит шанс рассмотрения — "
                               "откройте историю или уточните доказательства."})

    if not mailbox:
        await _store(pool, owner_id, clean, ref_id, status="no_mailbox",
                     recipient=", ".join(recipients), sent_at=None)
        return _with_label({"status": "no_mailbox", "ref_id": ref_id, "recipients": recipients,
                "escalation": escalation,
                "message": "Почтовый ящик не подключён. Подключите свою почту "
                           "(раздел почты), и жалоба уйдёт с неё."})

    card = await _ensure_card(clean.get("target") or "",
                              data.get("card") if isinstance(data.get("card"), dict) else None)
    rights_holder = str(data.get("rights_holder") or data.get("rights_holder_email") or "").strip()
    sender_email = (mailbox.get("email") or "")
    sender_name = str(data.get("sender_name") or "").strip()
    letters = compose_legal_letters(
        clean, card, ref_id=ref_id, rights_holder=rights_holder,
        sender_email=sender_email, sender_name=sender_name, now=now)
    avatar = card.get("avatar") if card else None
    recipients = list(dict.fromkeys(
        r for rcpts, _s, _b in letters for r in rcpts))

    if send_fn is None:
        async def _one(mb, rcpts, subj, bd):  # noqa: E731 — pool в замыкании
            return await _send_mail_with_image(
                pool, mb, rcpts, subj, bd, avatar,
                filename=f"{(card.get('username') or 'profile')}_avatar.jpg")
        send_one = _one
    else:
        send_one = send_fn

    ok = True
    err = ""
    sent_n = 0
    try:
        for rcpts, subj, bd in letters:
            ok1, err1 = await send_one(mailbox, rcpts, subj, bd)
            if ok1:
                sent_n += 1
            else:
                ok = False
                err = err1 or err
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e)[:160]
    status = "sent" if ok else ("sent" if sent_n else "send_failed")
    await _store(pool, owner_id, clean, ref_id, status=status,
                 recipient=", ".join(recipients), sent_at=(now if ok else None),
                 error=(None if ok else err),
                 api_status=("accepted_by_api" if ok else "api_error"),
                 user_confirmed_at=(now if ok and data.get("user_confirmed") else None))
    from services import report_case as _rc
    return _with_label({"status": status, "ref_id": ref_id, "recipients": recipients,
            "escalation": escalation, "error": (None if ok else err),
            "note": "Запрос ушёл в Telegram/на abuse-адрес. Это НЕ подтверждение "
                    "рассмотрения и НЕ подтверждение удаления или блокировки — "
                    "решение за модерацией."
                    if ok else "Не удалось отправить письмо с вашего ящика."})


async def send_report_multi(pool, owner_id: int, data: Any, mailbox_ids: list[int], *,
                            send_fn: Optional[SendFn] = None,
                            now: Optional[datetime] = None,
                            check_duplicate: bool = True) -> dict:
    """Отправить жалобу с НЕСКОЛЬКИХ ящиков оператора (по одному письму с каждого).

    Единый модуль Жалоб: оператор выбирает один или несколько своих подключённых
    ящиков, и с каждого уходит отдельное письмо в компетентный орган с
    автоподстановкой текста по категории. Исход по ФАКТУ, по каждому ящику
    отдельно (sent/send_failed/no_mailbox/invalid) — без ложного успеха.

    Валидация обращения — ОДИН раз: если ссылки/контекст неполны, не шлём ни
    одного письма и возвращаем ошибку (иначе каждый ящик вернул бы тот же список).

    `check_duplicate=False` — когда вызывающий уже проверил повтор (или это
    второй вектор ТОГО ЖЕ запроса: in-app только что положил свой журнал с тем
    же fingerprint, и письма молча считались бы его дублем).
    """
    ids: list[int] = []
    for raw in (mailbox_ids or []):
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    # Дедуп, сохраняя порядок.
    ids = list(dict.fromkeys(ids))
    if not ids:
        return _with_label({"status": "invalid", "errors": ["Не выбран ни один почтовый ящик"],
                "requested": 0, "sent": 0, "failed": 0, "no_mailbox": 0, "results": []})

    clean, errors = validate_report(data)
    if errors:
        return _with_label({"status": "invalid", "errors": errors, "requested": len(ids),
                "sent": 0, "failed": 0, "no_mailbox": 0, "results": []})

    # Дедуп — один на пакет. Раньше send_report проверял его на КАЖДОМ ящике:
    # после успеха первого остальные отвечали needs_review и не уходили —
    # «выбор ящиков» сводился к одному письму.
    if check_duplicate:
        dup = await find_recent_duplicate(pool, owner_id, clean)
        if dup:
            return _with_label({"status": "needs_review", "ref_id": dup.get("ref_id"),
                    "requested": len(ids), "sent": 0, "failed": 0, "no_mailbox": 0,
                    "results": [], "duplicate_of": dup,
                    "message": "Похожее обращение уже отправлялось "
                               f"({dup.get('ref_id')}, {dup.get('created_at')}). "
                               "Повторная отправка не увеличит шанс рассмотрения — "
                               "откройте историю или уточните доказательства."})

    results: list[dict] = []
    sent = failed = no_mailbox = 0
    recipients: list[str] = []
    escalation: list[str] = escalation_for(clean["category"])
    # Карточку тянем ОДИН раз на пакет: иначе N ящиков = N походов на t.me.
    shared_card = await _ensure_card(
        clean.get("target") or "",
        data.get("card") if isinstance(data.get("card"), dict) else None)
    for mid in ids:
        res = await send_report(pool, owner_id,
                                {**clean, "mailbox_id": mid, "card": shared_card},
                                send_fn=send_fn, now=now, check_duplicate=False)
        status = res.get("status")
        recipients = res.get("recipients") or recipients
        if status == "sent":
            sent += 1
        elif status == "no_mailbox":
            no_mailbox += 1
        else:
            failed += 1
        results.append({"mailbox_id": mid, "status": status,
                        "status_label": res.get("status_label"),
                        "ref_id": res.get("ref_id"), "error": res.get("error")})
    return _with_label({
        "status": "sent" if sent else ("no_mailbox" if no_mailbox and not failed else "send_failed"),
        "requested": len(ids), "sent": sent, "failed": failed,
        "no_mailbox": no_mailbox, "results": results,
        "recipients": recipients, "escalation": escalation,
    })


async def _store(pool, owner_id: int, clean: dict, ref_id: str, *, status: str,
                 recipient: str, sent_at, error: Optional[str] = None,
                 channel: str = "email", api_status: Optional[str] = None,
                 user_confirmed_at=None, op_id: Optional[int] = None) -> None:
    """Журнал обращения (метаданные, не материал). Fail-soft.

    status — из services.report_case (sent хранится как submitted для новых
    записей; «sent» остаётся читаемым как submitted).
    """
    import json
    from services import report_case as _rc
    stored_status = _rc.SUBMITTED if status == "sent" else status
    fp = _rc.evidence_fingerprint(clean.get("target") or "",
                                  clean.get("evidence") or [])
    try:
        await pool.execute(
            "INSERT INTO abuse_reports(owner_id, ref_id, target, category, evidence, "
            "context, recipient, status, error, sent_at, channel, api_status, "
            "user_confirmed_at, evidence_fingerprint, op_id) "
            "VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)",
            int(owner_id), ref_id, clean["target"], clean["category"],
            json.dumps(clean["evidence"], ensure_ascii=False), clean["context"],
            recipient, stored_status, (error or None), sent_at,
            channel, api_status, user_confirmed_at, fp, op_id)
    except Exception:
        # Старая схема без новых колонок — пишем минимум, чтобы журнал не пропал.
        try:
            await pool.execute(
                "INSERT INTO abuse_reports(owner_id, ref_id, target, category, evidence, "
                "context, recipient, status, error, sent_at) "
                "VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9,$10)",
                int(owner_id), ref_id, clean["target"], clean["category"],
                json.dumps(clean["evidence"], ensure_ascii=False), clean["context"],
                recipient, stored_status, (error or None), sent_at)
        except Exception:
            log.debug("abuse_report._store failed owner=%s ref=%s", owner_id, ref_id, exc_info=True)


async def find_recent_duplicate(pool, owner_id: int, clean: dict,
                                *, hours: int = 72) -> Optional[dict]:
    """Недавнее такое же дело (та же цель + те же доказательства)."""
    from services import report_case as _rc
    fp = _rc.evidence_fingerprint(clean.get("target") or "",
                                  clean.get("evidence") or [])
    try:
        row = await pool.fetchrow(
            "SELECT ref_id, status, created_at FROM abuse_reports "
            "WHERE owner_id=$1 AND evidence_fingerprint=$2 "
            "  AND created_at > now() - make_interval(hours => $3) "
            "ORDER BY created_at DESC LIMIT 1",
            int(owner_id), fp, int(hours))
    except Exception:
        return None
    if not row:
        return None
    # Неполная запись/иная выборка — не считаем дублем (не KeyError).
    ref = row["ref_id"] if "ref_id" in row.keys() else None
    if not ref:
        return None
    created = row["created_at"] if "created_at" in row.keys() else None
    return {"ref_id": ref, "status": (row["status"] if "status" in row.keys() else None),
            "created_at": created.isoformat() if created else None}


def _history_where(owner_id: int, q: str | None, status: str | None) -> tuple[str, list]:
    """Условие журнала обращений и его аргументы — одно на список и на счёт."""
    filters = ["owner_id=$1"]
    args: list = [int(owner_id)]
    if status:
        st = str(status).strip().lower()
        if st == "submitted":
            filters.append("status IN ($2, 'submitted')")
            args.append("sent")
        else:
            filters.append(f"status=${len(args) + 1}")
            args.append(st)
    if q:
        args.append(f"%{str(q).strip()}%")
        filters.append(
            f"(target ILIKE ${len(args)} OR ref_id ILIKE ${len(args)} "
            f"OR category ILIKE ${len(args)})")
    return " AND ".join(filters), args


async def history_total(pool, owner_id: int, *,
                        q: str | None = None, status: str | None = None) -> int:
    """Сколько всего обращений под ЭТИМ срезом.

    Раньше экран брал общее число дел и ставил его рядом с найденными по
    запросу: «Показаны 3 из 212» — число не о том, что видно.
    """
    where, args = _history_where(owner_id, q, status)
    try:
        row = await pool.fetchrow(
            f"SELECT COUNT(*) AS n FROM abuse_reports WHERE {where}", *args)
    except Exception:
        return 0
    return int((row and row["n"]) or 0)


async def history(pool, owner_id: int, limit: int = 30, *,
                  q: str | None = None, status: str | None = None,
                  offset: int = 0) -> list[dict]:
    """Последние обращения оператора (журнал, метаданные).

    q — подстрока по цели/ref_id/категории; status — фильтр (sent≈submitted);
    offset — страница: без него тридцать первое дело было недостижимо.
    """
    from services import report_case as _rc
    lim = max(1, min(int(limit), 100))
    off = max(0, int(offset))
    where, args = _history_where(owner_id, q, status)
    sql_new = (
        "SELECT ref_id, target, category, status, recipient, created_at, sent_at, "
        "channel, api_status, user_confirmed_at, evidence, context "
        f"FROM abuse_reports WHERE {where} ORDER BY created_at DESC, id DESC "
        f"LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}")
    sql_old = (
        "SELECT ref_id, target, category, status, recipient, created_at, sent_at "
        f"FROM abuse_reports WHERE {where} ORDER BY created_at DESC, id DESC "
        f"LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}")
    try:
        rows = await pool.fetch(sql_new, *args, lim, off)
    except Exception:
        try:
            rows = await pool.fetch(sql_old, *args, lim, off)
        except Exception:
            return []
    out = []
    for r in rows or []:
        # asyncpg отдаёт keys() ОДНОРАЗОВЫМ итератором: первая же проверка
        # «поле есть?» его съедала, и все следующие оказывались ложными. Живой
        # журнал из-за этого приходил почти пустым — без ref_id, цели,
        # категории, получателя и даты, хотя в базе всё лежало.
        keys = set(r.keys())
        st = r["status"] if "status" in keys else "unknown"
        # «sent» из старых записей = запрос ушёл, не «модерация одобрила».
        label_key = _rc.SUBMITTED if st == "sent" else st
        evidence = []
        raw_ev = r["evidence"] if "evidence" in keys else None
        if isinstance(raw_ev, str):
            try:
                import json as _json
                evidence = list(_json.loads(raw_ev) or [])
            except Exception:
                evidence = []
        elif isinstance(raw_ev, (list, tuple)):
            evidence = list(raw_ev)
        created = r["created_at"] if "created_at" in keys else None
        sent_at = r["sent_at"] if "sent_at" in keys else None
        cat_key = r["category"] if "category" in keys else ""
        cat_label = (CATEGORIES.get(cat_key) or {}).get("label") or cat_key
        out.append({
            "ref_id": r["ref_id"] if "ref_id" in keys else None,
            "target": r["target"] if "target" in keys else "",
            "category": cat_key,
            "category_label": cat_label,
            "status": st,
            "status_label": _rc.ui_status(label_key),
            "recipient": (r["recipient"] if "recipient" in keys else "") or "",
            "channel": r["channel"] if "channel" in keys else "email",
            "api_status": r["api_status"] if "api_status" in keys else None,
            "evidence": evidence,
            "context": (r["context"] if "context" in keys else "") or "",
            "created_at": created.isoformat() if created else None,
            "sent_at": sent_at.isoformat() if sent_at else None,
            "moderation_outcome": None,
        })
    return out
