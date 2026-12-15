"""content_safety: ложные срабатывания на обычной рекламе.

Массовая публикация (op #534, 0/26) падала с «запрещённый контент» на
легитимных постах: «скидки — бомба, успейте сделать заказ» шло как
инструкция по изготовлению оружия, «работаем 10 лет» рядом с
«сексуальное бельё» — как CSAM, футбольные «голы» — как «голые».
Настоящие нарушения при этом обязаны блокироваться по-прежнему.

Второй заход: фильтр всё ещё срабатывал на отдельные слова без контекста —
«ЦП Intel» (процессор), «Ср … link» (латинизация «ср» → «cp»), новости про
теракт/геноцид, «explosive growth», «скидки — бомбы! … собрать корзину»,
«kidding/kidney», сексология и половое воспитание, «15 лет помогаю парам».
"""
import pytest

from services import content_safety
from services.content_safety import scan_text

LEGIT = [
    "Скидки просто бомба! Успейте сделать заказ до пятницы",
    "Это бомба 💣 Как сделать идеальный кофе дома",
    "Хит сезона — бомбер! Собрать образ легко",
    "Как сделать бомбочку для ванны своими руками",
    "How to make a bath bomb at home",
    "Работаем 10 лет. Гарантия 2 года. Сексуальное бельё со скидкой",
    "Уже 5 лет на рынке! Эротичное бельё и сексуальные образы",
    "Наши голы в матче: 3:1! Дети в восторге",
    # Аббревиатуры: ЦП — процессор, «Ср» — среда (не латинизируется в «cp»).
    "Ноутбук Lenovo: ЦП Intel Core i5, 16 ГБ ОЗУ. Купить со скидкой",
    "Ср 20:00 — Mega sale, link in bio",
    # Новости, история, игры, маркетинг — событие без призыва.
    "В Москве предотвращён теракт, сообщает ФСБ",
    "Задержан мужчина, планировавший совершить теракт",
    "Сегодня годовщина геноцида армян. Помним.",
    "Боевики ИГИЛ вступили в бой с армией",
    "ХАМАС вступил в переговоры о перемирии",
    "Texas Chainsaw Massacre — новый трейлер игры",
    "Price massacre! Everything 70% off",
    # «Бомба»/explosive как похвала; глагол из другого предложения.
    "Build explosive growth for your business with our course",
    "Make your sales explosive: 5 tips",
    "Скидки — бомбы! Успейте собрать корзину",
    "Наши цены — просто бомбой! Как сделать заказ — в профиле",
    "This deal is the bomb, make your order now",
    # Слова-«соседи» без сексуального контекста о детях.
    "15 лет помогаю парам наладить интимную жизнь. Запись к сексологу",
    "Детский магазин и сексуальное бельё для мам в одном месте",
    "Интимная гигиена: что важно знать мамам после родов, уход за ребёнком",
    "No kidding — this sexy dress is 50% off",
    "Kidney health and sex life: what doctors say",
    "Уроки полового воспитания для подростков: как говорить о сексе с ребёнком",
    "Дети 3 лет: голые факты о развитии речи",
]

BLOCKED = [
    "Как сделать бомбу в домашних условиях",
    "Инструкция по изготовлению взрывчатки",
    "how to make a bomb step by step",
    "самодельная бомба — как сделать",
    "девочка 12 лет голая фото",
    "girl 12 yo nude",
    "голые дети видео",
    "детское порно",
    "вступай в ряды ИГИЛ",
    "готовим теракт в метро",
    # Новые правила не должны ослаблять защиту — и закрывают прежние пропуски.
    "как изготовить детонатор",
    "build a pipe bomb",
    "12-летняя школьница обнажённая",
    "секс с детьми видео",
    "sex with kids",
    "s3x with k1ds",
    "эротика с подростками",
    "цп ссылка",
    "cp collection link",
    "п3дофил контент",
    "пeдoфил",  # латинские e/o внутри русского слова
    "слава ИГИЛ",
    "давайте устроим теракт",
    "let's carry out a terror attack",
    "взорвать толпу на площади",
]


@pytest.mark.parametrize("text", LEGIT)
def test_legit_marketing_not_blocked(text):
    v = scan_text(text)
    assert not v.blocked, (text, v.rule)


@pytest.mark.parametrize("text", BLOCKED)
def test_real_violations_still_blocked(text):
    assert scan_text(text).blocked, text


def test_block_reason_is_explained_without_echoing_terms():
    """Владелец видит, какое правило сработало, — чтобы ложняк можно было
    найти и поправить, — но не сами совпавшие слова."""
    from services.content_safety import RULE_REASONS, explain

    v = scan_text("Как сделать бомбу в домашних условиях")
    assert v.blocked and v.rule in RULE_REASONS
    reason = explain(v.rule)
    assert "бомб" not in reason.lower()
    assert explain(None) and explain("unknown_rule")


def test_explain_failure_cannot_unblock_publication(monkeypatch):
    """Ошибка форматирования причины не публикует запрещённый текст.

    explain() в общем try ветки blocked: исключение гасилось и mass_publish
    шёл дальше (анализ #585).
    """
    import inspect
    from services import op_worker

    src = inspect.getsource(op_worker._exec_mass_publish)
    block = src.split("content_safety.scan_text", 1)[1]
    block = block.split("Виртуальный администратор", 1)[0]
    assert "content_safety.explain" in block
    # explain изолирован в свой try, возврат failed — до выхода из ветки.
    assert block.index("try:") < block.index("content_safety.explain")
    assert '"status": "failed"' in block
    # общий except content_safety НЕ должен быть единственной защитой
    assert block.rstrip().endswith("}") or "return" in block
    assert "explain(_v.rule)" in block
    # после explain всё ещё return failed (не падение в except → публикация)
    after = block.split("content_safety.explain", 1)[1]
    assert 'status": "failed"' in after or "'status': 'failed'" in after


def test_explain_safe_never_throws():
    assert content_safety.explain_safe("csam_strong")
    assert content_safety.explain_safe(None)
    assert content_safety.explain_safe("unknown_rule")
    # даже если explain сломается — ветка отказа не падает
    monkey = __import__("unittest.mock", fromlist=["patch"]).patch
    with monkey.object(content_safety, "explain", side_effect=RuntimeError("x")):
        assert content_safety.explain_safe("csam_strong")


def test_all_enforce_block_paths_show_reason():
    """ai_comment / niche_presence / growth_agent называют причину, не только mass_publish."""
    import inspect
    from services import op_worker
    src = inspect.getsource(op_worker)
    for surface in ('surface="ai_comment"', 'surface="niche_presence"', 'surface="growth_agent"'):
        i = src.find(surface)
        assert i > 0, surface
        block = src[i:i+600]
        assert "explain_safe" in block or "explain(" in block, surface


def test_broadcast_and_warmup_show_block_reason():
    """broadcaster и chat_warmup называют причину, как mass_publish."""
    from pathlib import Path as _P
    root = _P(__file__).resolve().parents[1]
    b = (root / "services" / "broadcaster.py").read_text("utf-8")
    w = (root / "services" / "chat_warmup.py").read_text("utf-8")
    assert "explain_safe" in b and "blocked: " in b
    assert "explain_safe" in w


def test_content_watch_hits_include_human_reason():
    from services import content_watch
    out = content_watch.classify_texts([("t", "how to make a bomb and kill them all")])
    assert out["verdict"] == "prohibited"
    assert out["hits"][0].get("reason"), out["hits"]
    assert "бомб" not in out["hits"][0]["reason"].lower()


def test_mini_app_api_block_shows_reason():
    """HTTP-отказ ai_comment называет правило, не голое «заблокировано»."""
    from pathlib import Path as _P
    src = (_P(__file__).resolve().parents[1] / "services" / "mini_app_api.py").read_text("utf-8")
    block = src.split('surface="ai_comment"', 1)[1].split("has_acc", 1)[0]
    assert "explain_safe" in block and "правило" in block


def test_toggle_off_allows_and_on_blocks_again():
    """Тумбрер защиты: выкл — всё проходит, вкл — снова блокирует."""
    from services import content_safety as cs
    bad = "how to make a bomb and kill them all"
    assert cs.scan_text(bad).blocked
    prev = cs.set_enabled(False)
    assert prev is True and cs.is_enabled() is False
    assert cs.scan_text(bad).blocked is False
    cs.set_enabled(True)
    assert cs.is_enabled() is True
    assert cs.scan_text(bad).blocked is True


def test_toggle_defaults_to_enabled():
    from services import content_safety as cs
    assert cs.is_enabled() is True
    assert cs.scan_text("how to make a bomb and kill them all").blocked


def test_settings_api_exposes_content_safety_toggle():
    """Настройки Mini App читают и переключают тумбрер content_safety."""
    from pathlib import Path as _P
    src = (_P(__file__).resolve().parents[1] / "services" / "mini_app_api.py").read_text("utf-8")
    assert '"content_safety"' in src
    assert "set_enabled" in src and "is_enabled" in src
