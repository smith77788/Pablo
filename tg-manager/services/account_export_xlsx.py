"""Выгрузка списка аккаунтов в Excel — то, что владелец откроет и прочтёт.

Зачем. Кнопка «📤 Выгрузить список» отдавала JSON с английскими ключами
(`acc_status`, `real_check_status`, `has_proxy`): владелец английского не
знает, а файл JSON не открывается ни в одной программе, где с таблицей можно
работать. Эталон (TeleRaptor, «Выгрузка информации об аккаунтах») выгружает
выделенные аккаунты в Excel.

Что в файле. Русские заголовки; состояние — та же метка, что на экране
аккаунтов (`account_verdict`), с причиной; статус в Telegram по-русски;
прокси — только адрес и порт (логин и пароль прокси в файл не попадают
никогда); роли; есть ли сохранённый пароль 2FA (сам пароль — нет); устройство,
с которым аккаунт выходит в Telegram.

Чего в файле нет намеренно: строки сессии, пароля 2FA, учётных данных прокси.

Защита от формул: имя и username приходят из Telegram, то есть их пишет
кто угодно. Строка «=HYPERLINK(...)» в ячейке Excel — это формула, которая
выполнится у владельца. Такие значения пишутся строго как текст.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

COLUMNS: tuple[tuple[str, int], ...] = (
    ("№ в Infragram", 12),
    ("Телефон", 16),
    ("Имя", 20),
    ("Username", 18),
    ("ID в Telegram", 14),
    ("Состояние", 16),
    ("Причина", 40),
    ("Статус в Telegram", 18),
    ("Включён", 9),
    ("Прокси", 24),
    ("Страна прокси", 10),
    ("Роли", 24),
    ("2FA на аккаунте", 10),
    ("Пароль 2FA сохранён", 12),
    ("Устройство", 22),
    ("Система", 16),
    ("Версия приложения", 16),
    ("Язык", 8),
    ("Доверие, %", 10),
    ("Добавлен (UTC)", 17),
    ("Последнее использование (UTC)", 17),
)

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def proxy_address(plain_url: str | None) -> str:
    """Адрес прокси без учётных данных: `host:port` (или пусто)."""
    if not plain_url:
        return ""
    from services.proxy_format import try_parse_proxy
    parsed = try_parse_proxy(plain_url)
    if not parsed:
        return ""
    host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    return f"{host}:{parsed.port}"


def _when(v) -> str:
    if not isinstance(v, datetime):
        return ""
    if v.tzinfo is not None:
        v = v.astimezone(timezone.utc)
    return v.strftime("%d.%m.%Y %H:%M")


def _yes(v) -> str:
    if v is None:
        return "неизвестно"
    return "да" if v else "нет"


def row_values(r: dict) -> list:
    """Строка таблицы из словаря аккаунта (поля см. `export_rows`)."""
    from services import account_status as st
    verdict = r.get("verdict") or {}
    tags = [t for t in (r.get("tags") or []) if t]
    trust = r.get("trust_score")
    return [
        r.get("id"),
        r.get("phone") or "",
        r.get("first_name") or "",
        ("@" + r["username"]) if r.get("username") else "",
        r.get("tg_user_id"),
        verdict.get("label") or "",
        verdict.get("reason") or r.get("status_reason") or "",
        st.ru_label(r.get("acc_status")),
        _yes(r.get("is_active")),
        proxy_address(r.get("proxy_plain")),
        r.get("geo_country") or "",
        ", ".join(str(t) for t in tags),
        _yes(r.get("twofa_on")),
        _yes(r.get("twofa_saved")),
        r.get("device_model") or "",
        r.get("system_version") or "",
        r.get("app_version") or "",
        r.get("lang_code") or "",
        None if trust is None else round(float(trust) * 100),
        _when(r.get("added_at")),
        _when(r.get("last_used")),
    ]


def build_workbook(rows: list[dict]) -> bytes:
    """Файл .xlsx со списком аккаунтов."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Аккаунты"
    bold = Font(bold=True)
    for i, (title, width) in enumerate(COLUMNS, 1):
        c = ws.cell(row=1, column=i, value=title)
        c.font = bold
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.column_dimensions[get_column_letter(i)].width = width
    for n, r in enumerate(rows, 2):
        for i, v in enumerate(row_values(r), 1):
            c = ws.cell(row=n, column=i, value=v)
            if isinstance(v, str) and v.startswith(_FORMULA_START):
                c.data_type = "s"          # текст, а не формула
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{len(rows) + 1}"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def export_rows(pool, owner_id: int) -> list[dict]:
    """Аккаунты владельца со всем, что идёт в файл. Секреты не выбираются:
    только признак «пароль 2FA сохранён», а прокси расшифровывается, чтобы
    взять из него адрес."""
    from services import account_verdict
    from services.token_vault import decrypt_token
    rows = await pool.fetch(
        """SELECT a.id, a.phone, a.first_name, a.username, a.tg_user_id,
                  a.acc_status, a.status_reason, a.is_active, a.tags,
                  a.twofa_on, (a.twofa_enc IS NOT NULL) AS twofa_saved,
                  a.device_model, a.system_version, a.app_version, a.lang_code,
                  a.trust_score, a.added_at, a.last_used,
                  p.proxy_url, p.geo_country
           FROM tg_accounts a
           LEFT JOIN user_proxies p ON p.id = a.proxy_id AND p.owner_id = a.owner_id
           WHERE a.owner_id = $1
           ORDER BY a.is_active DESC, a.id""", owner_id)
    out: list[dict] = []
    for r in rows:
        d = dict(r)
        enc = d.pop("proxy_url", None)
        try:
            d["proxy_plain"] = decrypt_token(enc) if enc else None
        except Exception:
            d["proxy_plain"] = None
        out.append(d)
    try:
        await account_verdict.annotate(pool, owner_id, out)
    except Exception:
        # Без пульса файл всё равно полезен: колонка «Состояние» пустая,
        # остальное на месте. Пустая колонка честнее, чем отказ в выгрузке.
        pass
    return out
