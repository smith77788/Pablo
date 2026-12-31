"""PDF-отчёт по одной операции: что произошло, что удалось, что упало, что пропущено.

Замысел, пункт 7: отчёт по каждой операции — сообщением, CSV и PDF. CSV
(журнал целиком) был, PDF — нет ни у одной операции. PDF нужен, чтобы отчёт
можно было переслать или распечатать как документ: с итогом наверху, счётчиками
целей и списком неудач с причинами, а не таблицей на тысячи строк.

Счётчики — те же, что на карточке операции (op_status.target_breakdown), чтобы
документ и экран не называли одну операцию по-разному.

Страницы рисуются через Pillow (он уже в зависимостях продукта) шрифтом
DejaVu из образа — у PDF-библиотек в зависимостях нет кириллицы из коробки.
Цена — текст в PDF картинкой, а не выделяемый; для отчёта это допустимо, а
выделяемый журнал целиком есть в CSV.
"""
from __future__ import annotations

import datetime as _dt
import io
import textwrap
from typing import Iterable

_FONT_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)
_BOLD_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)

# A4 при 110 точках на дюйм: читается на телефоне и печатается.
PAGE_W, PAGE_H = 910, 1286
MARGIN = 60
LIST_CAP = 400   # строк неудач/пропусков/успехов в документе; остальное — в CSV


class FontMissing(RuntimeError):
    """Нет шрифта с кириллицей — без него PDF вышел бы квадратиками."""


def _font(paths: tuple[str, ...], size: int):
    from PIL import ImageFont
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    raise FontMissing("Не найден шрифт с кириллицей для PDF")


def _fmt_time(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.astimezone(_dt.timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    return str(value)


class _Pages:
    def __init__(self):
        from PIL import Image, ImageDraw
        self._Image, self._Draw = Image, ImageDraw
        self.body = _font(_FONT_PATHS, 17)
        self.small = _font(_FONT_PATHS, 14)
        self.bold = _font(_BOLD_PATHS, 19)
        self.title = _font(_BOLD_PATHS, 26)
        self.pages = []
        self._new()

    def _new(self):
        img = self._Image.new("L", (PAGE_W, PAGE_H), 255)
        self.pages.append(img)
        self.draw = self._Draw.Draw(img)
        self.y = MARGIN

    def _ensure(self, height: int):
        if self.y + height > PAGE_H - MARGIN:
            self._new()

    def _width(self, font) -> int:
        # Сколько символов влезает в строку: по ширине «среднего» символа.
        avg = max(1, int(font.getlength("абвгдежзик0123456789") / 20))
        return max(20, (PAGE_W - 2 * MARGIN) // avg)

    def text(self, text: str, font=None, color=0, gap: int = 6, indent: int = 0):
        font = font or self.body
        size = getattr(font, "size", 17)
        width = self._width(font) - indent // max(1, size // 2)
        for para in str(text).split("\n"):
            for line in (textwrap.wrap(para, width=width, break_long_words=True) or [""]):
                self._ensure(size + gap)
                self.draw.text((MARGIN + indent, self.y), line, font=font, fill=color)
                self.y += size + gap

    def space(self, h: int = 12):
        self.y += h

    def rule(self):
        self._ensure(14)
        self.draw.line((MARGIN, self.y + 6, PAGE_W - MARGIN, self.y + 6), fill=90, width=2)
        self.y += 14

    def finish(self) -> bytes:
        total = len(self.pages)
        for i, page in enumerate(self.pages, 1):
            d = self._Draw.Draw(page)
            d.text((MARGIN, PAGE_H - MARGIN + 18), f"Infragram · страница {i} из {total}",
                   font=self.small, fill=60)
        buf = io.BytesIO()
        # Чёрно-белые страницы: текст на белом сжимается без потерь и в разы
        # меньше серого JPEG — отчёт на десятки страниц остаётся лёгким.
        pages = [pg.point(lambda v: 255 if v > 160 else 0).convert("1") for pg in self.pages]
        first, rest = pages[0], pages[1:]
        first.save(buf, format="PDF", save_all=True, append_images=rest, resolution=110.0)
        return buf.getvalue()


# Признаки частых причин сбоя в уже переведённом тексте журнала
# (op_errors.russify_telegram_text): по ним совет называет, что чинить ДО повтора.
_CAUSES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("session", ("войдите в аккаунт заново", "сессия", "вход в аккаунт отозван"),
     "перезайдите в эти аккаунты — с мёртвой сессией повтор упадёт снова"),
    ("network", ("прокси", "подключиться к Telegram", "соединение с Telegram", "не ответил вовремя"),
     "проверьте прокси этих аккаунтов на экране «Прокси»"),
    ("flood", ("подождать", "флуд", "слишком много запросов"),
     "повторите позже: Telegram просил подождать"),
    ("rights", ("права администратора", "запрещено писать", "закрыт"),
     "выдайте аккаунтам права или уберите эти цели — без прав повтор не поможет"),
)


def _targets(n: int) -> str:
    """«1 цель», «2 цели», «5 целей»."""
    n10, n100 = n % 10, n % 100
    word = "цель" if n10 == 1 and n100 != 11 else (
        "цели" if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else "целей")
    return f"{n} {word}"


def next_steps(events: Iterable[dict], *, finished: bool = True) -> list[str]:
    """Что делать дальше — советом по итогу, а не перечнем (ТЗ 27.05, раздел 14).

    Отчёт говорил, что произошло, что удалось, упало и пропущено, но не
    подсказывал шаг. Здесь шаги выводятся из тех же записей по целям, что
    идут в отчёт: сначала то, что мешает повтору, потом сам повтор.
    """
    counts: dict[str, int] = {}
    causes: dict[str, int] = {}
    for e in events:
        st = e.get("state")
        counts[st] = counts.get(st, 0) + 1
        if st == "failed":
            msg = str(e.get("message") or "").lower()
            for key, marks, _ in _CAUSES:
                if any(m.lower() in msg for m in marks):
                    causes[key] = causes.get(key, 0) + 1
                    break
    out: list[str] = []
    if not finished:
        out.append("Операция ещё идёт: отчёт неполный. Скачайте его снова, когда она завершится.")
    for key, _, advice in _CAUSES:
        if causes.get(key):
            out.append(f"Упавших по этой причине — {causes[key]}: {advice}.")
    failed = counts.get("failed", 0)
    if failed:
        out.append(f"Повторите только упавшие ({failed}): «↺ Только упавшие» в «Очереди операций». "
                   "Успешные цели второй раз не берутся.")
    if counts.get("needs_check"):
        out.append(f"Сверьте вручную {_targets(counts['needs_check'])}: Telegram не ответил, "
                   "действие могло пройти. Повтор по ним может дать дубль.")
    if counts.get("deferred") and finished:
        out.append(f"Отложено {_targets(counts['deferred'])}: операция возьмёт их сама в своё окно.")
    if counts.get("skipped") and not failed:
        out.append(f"Пропущено {_targets(counts['skipped'])} сознательно, причины ниже. Повторять их не нужно, "
                   "если причина вас устраивает.")
    if finished and not out:
        done = counts.get("done", 0)
        out.append(f"Делать ничего не нужно: прошли все ({_targets(done)})." if done
                   else "Записей по целям нет — проверьте карточку операции.")
    return out


def build(op: dict, breakdown: dict, events: Iterable[dict], *, generated_at=None) -> bytes:
    """PDF одной операции.

    op — поля карточки: id, title (что за действие), status_label, created_at,
    started_at, finished_at, total_items, done_items.
    breakdown — op_status.target_breakdown(...).
    events — последнее событие по каждой цели: {target, state, message, at},
    где state — ключ состояния цели из op_status.TARGET_STATES.
    """
    p = _Pages()
    p.text(f"Отчёт по операции #{op.get('id')}", p.title, gap=10)
    p.text(str(op.get("title") or ""), p.bold)
    p.space(4)
    p.text(f"Состояние: {op.get('status_label') or '—'}")
    p.text(f"Создана: {_fmt_time(op.get('created_at'))}   Начата: {_fmt_time(op.get('started_at'))}"
           f"   Завершена: {_fmt_time(op.get('finished_at'))}", p.small)
    p.text(f"Отчёт собран: {_fmt_time(generated_at or _dt.datetime.now(_dt.timezone.utc))}", p.small,
           color=100)
    if op.get("note"):
        p.text(str(op["note"]), p.small)
    p.rule()

    p.text("Итог по целям", p.bold)
    total = int(breakdown.get("total") or 0)
    states = breakdown.get("states") or []
    if states:
        for s in states:
            p.text(f"{s.get('label')}: {int(s.get('n') or 0)}", indent=12)
    else:
        p.text("Записей по целям нет.", indent=12)
    p.text(f"Всего целей: {total}", indent=12)
    p.rule()

    events = list(events)
    steps = next_steps(events, finished=bool(op.get("finished", True)))
    if steps:
        p.text("Что делать дальше", p.bold)
        for line in steps:
            p.text(f"• {line}", p.small, gap=4, indent=8)
        p.rule()
    groups = (
        ("failed", "Что не удалось — и почему"),
        ("needs_check", "Нужна сверка: ответ не пришёл"),
        ("skipped", "Что пропущено — и почему"),
        ("deferred", "Отложено"),
        ("done", "Что удалось"),
    )
    for key, title in groups:
        rows = [e for e in events if e.get("state") == key]
        if not rows:
            continue
        p.text(f"{title} ({len(rows)})", p.bold)
        for e in rows[:LIST_CAP]:
            target = str(e.get("target") or "—")
            msg = str(e.get("message") or "").strip()
            line = f"• {target}" + (f" — {msg}" if msg and key != "done" else "")
            p.text(line, p.small, gap=4, indent=8)
        if len(rows) > LIST_CAP:
            p.text(f"…и ещё {len(rows) - LIST_CAP}. Полный список — в выгрузке журнала (CSV).",
                   p.small, color=100, indent=8)
        p.space(8)
    return p.finish()
