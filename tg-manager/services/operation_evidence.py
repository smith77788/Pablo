"""Read-only search through an owner's recorded operation outcomes."""
from services.op_status import log_statuses_for_target_states
from services.secret_masking import redact_secrets

_MAX_DIAGNOSTIC_TEXT = 8192
_OVERSIZE_DIAGNOSTIC = "Диагностика слишком длинная для безопасного просмотра."


def safe_diagnostic_text(value: str | None, clip: int = _MAX_DIAGNOSTIC_TEXT) -> str | None:
    """Mask recognized credentials before clipping an outbound diagnostic."""
    if value is None or value == "":
        return value
    if len(value) > _MAX_DIAGNOSTIC_TEXT:
        return _OVERSIZE_DIAGNOSTIC[:clip]
    return redact_secrets(value, limit=len(value))[:clip]


VERDICTS = {
    "ok": log_statuses_for_target_states("done"),
    "failed": log_statuses_for_target_states("failed"),
    # Как и раньше, API-фильтр skipped включает также отложенные попытки.
    # Исходный статус строки сохраняется и не превращается в пропуск.
    "skipped": log_statuses_for_target_states("skipped", "deferred"),
}


AUDIT_EXPORT = 5000   # строк в файле журнала; сверх того файл честно говорит, сколько ещё

# Подписи исхода — те же слова, что на экране («✅ Удалось», «❌ Не удалось»,
# «⏭ Пропущено»). Второй словарь разошёлся бы с первым, и файл начал бы врать.
VERDICT_WORD = {"done": "удалось", "success": "удалось", "ok": "удалось",
                "failed": "не удалось", "error": "не удалось",
                "skipped": "пропущено", "deferred": "отложено"}


def _plural_rows(n: int) -> str:
    """«1 строка», «3 строки», «11 строк». ЧИСТАЯ. Число с чужим окончанием
    читается как чужой текст: владелец спотыкается и перечитывает."""
    n = abs(int(n)) % 100
    if 11 <= n <= 14:
        return "строк"
    n %= 10
    if n == 1:
        return "строка"
    if 2 <= n <= 4:
        return "строки"
    return "строк"


def audit_csv(entries: list[dict], total: int | None = None) -> bytes:
    """Журнал действий файлом: что делали, с кем и чем кончилось. ЧИСТАЯ.

    Журнал без выгрузки — не журнал: разобраться, почему вчера сорвалась
    рассылка, глядя в телефон по двести строк, нельзя, а показать это
    напарнику или приложить к разбору — тем более.
    """
    import io

    from services.security import safe_csv_writer

    buf = io.StringIO()
    w = safe_csv_writer(buf, delimiter=";")
    w.writerow(["Когда (UTC)", "Операция", "Тип", "Шаг", "Цель", "Исход", "Сообщение"])
    for e in entries:
        when = e.get("created_at")
        w.writerow([
            when.strftime("%Y-%m-%d %H:%M:%S") if hasattr(when, "strftime") else "",
            str(e.get("label") or ""), str(e.get("op_type") or ""),
            e.get("step_num") if e.get("step_num") is not None else "",
            str(e.get("target") or ""),
            VERDICT_WORD.get(str(e.get("status") or "").lower(), str(e.get("status") or "")),
            str(e.get("message") or ""),
        ])
    # Обрезка не молчит: иначе владелец примет файл за весь журнал.
    if total is not None and int(total) > len(entries):
        left = int(total) - len(entries)
        word = _plural_rows(left)
        w.writerow([f"… и ещё {left} {word}: в файле последние {len(entries)}",
                    "", "", "", "", "", ""])
    return buf.getvalue().encode("utf-8-sig")


# Сколько суток журнала показывать. Уборка держит строки завершённых
# операций 30 суток (db_maintenance._prune_operation_log), а экран брал только
# неделю: две недели назад операция в базе ЕСТЬ, а на экране её нет — и
# владелец думает, что журнал стёрся.
AUDIT_WINDOWS = (7, 30)
AUDIT_DAYS = 7


def audit_days(raw) -> int:
    """Окно журнала из запроса. ЧИСТАЯ. Чужое число — умолчание, а не отказ.

    Подставляется прямо в текст запроса, поэтому наружу отсюда выходит только
    одно из разрешённых чисел, а не то, что прислал клиент.
    """
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return AUDIT_DAYS
    return days if days in AUDIT_WINDOWS else AUDIT_DAYS


async def audit_page(pool, owner_id, limit, offset, query, verdict, days: int = AUDIT_DAYS):
    days = audit_days(days)
    rows = await pool.fetch(f"""
        WITH matching AS MATERIALIZED (
            SELECT ol.id, ol.created_at
            FROM operation_log ol JOIN operation_queue oq ON oq.id=ol.op_id
            WHERE oq.owner_id=$1 AND ol.created_at > now() - interval '{days} days'
              AND ($4='' OR strpos(lower(concat_ws(' ', ol.target, oq.label, oq.op_type, ol.message)), lower($4))>0)
              AND ($5::text[] IS NULL OR lower(ol.status)=ANY($5))
        ), page AS (
            SELECT ol.id, ol.op_id, ol.step_num, ol.target, ol.status, ol.message,
                   ol.created_at, oq.owner_id, oq.op_type, oq.label
            FROM (SELECT id, created_at FROM matching ORDER BY created_at DESC,id DESC LIMIT $2 OFFSET $3) p
            JOIN operation_log ol ON ol.id=p.id
            JOIN operation_queue oq ON oq.id=ol.op_id
        )
        SELECT t.total, p.id AS entry_id, p.op_id, p.step_num, p.target, p.status,
               p.message, p.created_at, p.owner_id, p.op_type, p.label
        FROM (SELECT count(*) AS total FROM matching) t LEFT JOIN page p ON true
        ORDER BY p.created_at DESC, p.id DESC
    """, owner_id, limit, offset, query, VERDICTS.get(verdict))
    entries = []
    for row in rows:
        if row["entry_id"] is not None:
            entry = dict(row)
            del entry["total"]
            for key in ("target", "message", "label"):
                entry[key] = safe_diagnostic_text(entry[key])
            entries.append(entry)
    return entries, int(rows[0]["total"])
