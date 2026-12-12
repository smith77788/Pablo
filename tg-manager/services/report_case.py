"""Дело о нарушении: честный жизненный цикл, целостность доказательств, дедуп.

Зачем модуль. Статус «отправлено» легко читается как «модерация рассмотрела».
Здесь — ОДИН источник статусов и одна нормализация доказательств на все вектора
(почта abuse_report, in-app mass_report, единый модуль Жалоб). Ничего не
отправляет: только валидация, отпечаток, дедуп и метаданные.

Инварианты:
  * submitted ≠ блокировка и ≠ решение модерации;
  * доказательства — ссылки/ID, не материал;
  * доказательства обязаны указывать на ЦЕЛЬ дела (не на чужой ресурс);
  * повтор того же дела (та же цель + те же ссылки) не уходит второй раз молча.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable

# ── Статусы ──────────────────────────────────────────────────────────────────
# Черновик собран, но не отправлен.
DRAFT = "draft"
# Требуется ручная проверка оператором (неоднозначная категория / мало данных).
NEEDS_REVIEW = "needs_review"
# Доказательств недостаточно — остаётся на этапе проверки, не уходит.
INSUFFICIENT_EVIDENCE = "insufficient_evidence"
# Оператор явно подтвердил отправку.
CONFIRMED = "confirmed"
# Запрос принят API Telegram / письмо ушло. НЕ решение модерации.
SUBMITTED = "submitted"
# Письмо/запрос не ушёл (сеть, SMTP, ошибка API).
SEND_FAILED = "send_failed"
# Нет подключённого ящика (только email-вектор).
NO_MAILBOX = "no_mailbox"
# Невалидные данные (категория, цель, материал вместо ссылок).
INVALID = "invalid"
# Неопределённый исход (связь оборвалась после отправки).
UNKNOWN = "unknown"

ERROR = "error"
UNKNOWN = "unknown"

TERMINAL_FOR_UI = frozenset({SUBMITTED, SEND_FAILED, NO_MAILBOX, INVALID, ERROR})

# Подпись статуса для UI. Ни одна строка НЕ утверждает решение модерации.
STATUS_RU: dict[str, str] = {
    DRAFT: "📝 Черновик",
    NEEDS_REVIEW: "🔍 Нужна проверка",
    INSUFFICIENT_EVIDENCE: "📎 Мало доказательств",
    CONFIRMED: "✅ Подтверждено вами",
    SUBMITTED: "📨 Запрос отправлен (решение за модерацией)",
    SEND_FAILED: "⚠️ Не ушло",
    NO_MAILBOX: "📭 Нет ящика",
    INVALID: "🚫 Неверные данные",
    ERROR: "💥 Ошибка",
    UNKNOWN: "❓ Исход неизвестен",
}

# ── Доказательства ───────────────────────────────────────────────────────────
# Парсим либерально (min 3 символа): валидация ввода — на фронте/abuse_report,
# здесь важно РАСПОЗНАТЬ ссылку и сверить её с целью, а не отбросить.
_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t\.me/(?:s/)?(?:c/\d+/\d+|[A-Za-z][\w]{2,31}/\d+)"
    r"|[A-Za-z][\w]{2,31})"
    r"$",
    re.I,
)
_MSG_LINK_RE = re.compile(
    r"^(?:https?://)?t\.me/(?:s/)?(?:c/\d+|([A-Za-z][\w]{2,31}))/(\d+)$",
    re.I,
)
_PEER_LINK_RE = re.compile(
    r"^(?:https?://)?t\.me/([A-Za-z][\w]{2,31})$",
    re.I,
)
_MATERIAL_RE = re.compile(r"(data:|base64[,;]|;base64|\.(jpg|jpeg|png|mp4|webm|gif)\b)", re.I)


@dataclass(frozen=True)
class EvidenceCheck:
    ok: bool
    refs: tuple[str, ...]
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


def normalize_ref(raw: str) -> str:
    """Каноническая строка-ссылка (нижний регистр host/username, без query)."""
    s = (raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"\?.*$", "", s)
    s = s.rstrip("/")
    if re.match(r"^-?\d+$", s):
        return s
    if s.startswith("@") and re.match(r"^@[A-Za-z][\w]{2,31}$", s):
        return "https://t.me/" + s[1:].lower()
    if s.lower().startswith("t.me/"):
        s = "https://" + s
    if s.lower().startswith("https://t.me/"):
        s = "https://" + s[len("https://"):].lower().replace("//", "/")
        # username в нижний регистр, message id — как есть
        m = re.match(r"(https://t\.me/(?:s/)?(?:c/(\d+)|([A-Za-z][\w]{3,31})))(?:/(\d+))?$", s)
        if m:
            head = m.group(1)
            uname = (m.group(3) or "").lower()
            if uname:
                head = f"https://t.me/{uname}"
            mid = m.group(4)
            return f"{head}/{mid}" if mid else head
    return s


def evidence_fingerprint(target: str, refs: Iterable[str]) -> str:
    """Стабильный отпечаток дела для дедупа: цель + отсортированные ссылки."""
    key = "|".join([normalize_ref(target).lower()]
                   + sorted(normalize_ref(r).lower() for r in refs if r))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def check_evidence(target: str, category: str, refs: Iterable[str]) -> EvidenceCheck:
    """Связь доказательств с целью и категорией. Без отправки.

    * ссылки/ID, не материал;
    * все ссылки — на ЦЕЛЬ дела (или её сообщения);
    * для категорий, где нужен конкретный пост, — хотя бы одна ссылка на сообщение.
    """
    errors: list[str] = []
    warnings: list[str] = []
    clean: list[str] = []
    t_norm = normalize_ref(target)
    t_key = ""
    m_t = _MSG_LINK_RE.match(t_norm.replace("https://", ""))
    if m_t:
        t_key = (m_t.group(1) or ("c/" + (m_t.group(2) or ""))).lower()
    else:
        m2 = _PEER_LINK_RE.match(t_norm.replace("https://", ""))
        if m2:
            t_key = m2.group(1).lower()
        elif (target or "").startswith("@"):
            t_key = target.lstrip("@").lower()
        else:
            t_key = t_norm.lower()

    if _MATERIAL_RE.search(" ".join(str(r) for r in refs)):
        errors.append("В доказательствах нельзя передавать сам материал — только ссылки/ID")

    for raw in refs:
        s = normalize_ref(str(raw or ""))
        if not s:
            continue
        if _MATERIAL_RE.search(s):
            errors.append("Нельзя прикладывать сам материал — только ССЫЛКИ и ID")
            continue
        if not (_MSG_LINK_RE.match(s.replace("https://", "")) or re.match(r"^-?\d+$", s)
                or s.lower().startswith("https://t.me/") or s.startswith("@")):
            errors.append(f"Доказательство не похоже на ссылку/ID Telegram: {raw}")
            continue
        # Привязка к цели: t.me/user/ID должен указывать на тот же username/id.
        m = _MSG_LINK_RE.match(s.replace("https://", ""))
        if m and t_key and not t_key.startswith("c/"):
            uname = (m.group(1) or "").lower()
            if uname and uname != t_key:
                errors.append(
                    f"Ссылка ведёт на другой ресурс (@{uname}, а цель @{t_key}). "
                    "Исправьте цель или доказательства.")
                continue
        clean.append(s)

    if not clean and not errors:
        errors.append("Нужна хотя бы одна проверяемая ССЫЛКА или ID на нарушение")

    cat = (category or "").strip().lower()
    has_msg = any(_MSG_LINK_RE.match(r.replace("https://", "")) or re.match(r"^-?\d+$", r)
                  for r in clean)
    if cat in {"csam", "intimate", "porn", "copyright", "privacy"} and not has_msg:
        warnings.append(
            "Для этой категории модерации обычно нужна ссылка на конкретное сообщение, "
            "а не только на ресурс — добавьте её, если она есть.")

    return EvidenceCheck(
        ok=not errors,
        refs=tuple(clean),
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def ui_status(status: str) -> str:
    return STATUS_RU.get(status or "", status or "—")


def is_moderation_outcome(status: str) -> bool:
    """Ни один известный статус не подтверждает решение модерации."""
    return False
