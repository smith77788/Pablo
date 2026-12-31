"""Под вкладкой «Ждут ответа» сверху тот, кто ждёт ДОЛЬШЕ всех.

Общий список входящих сортируется «самые свежие сверху», и срез ждущих
наследовал этот порядок: написавший минуту назад оказывался первым, а
забытый со вчера — в самом низу страницы из ста разговоров. Теряют как раз
тех, кто внизу, поэтому порядок среза перевёрнут, а экран говорит об этом
словом.
"""
import datetime as dt
from pathlib import Path

from services import unified_inbox

ROOT = Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app" / "screens" / "crm_inbox.js"


def _t(peer: int, hours_ago: float, waiting: bool = True) -> dict:
    at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_ago)
    return {"peer_user_id": peer, "last_at": at, "waiting": waiting,
            "channels": [], "unread": 0, "total": 1, "last_text": ""}


def test_дольше_всех_ждущий_сверху():
    rows = [_t(1, 0.1), _t(2, 30), _t(3, 5)]
    order = [t["peer_user_id"] for t in unified_inbox.by_longest_wait(rows)]
    assert order == [2, 3, 1], "забытый со вчера должен быть первым, а не последним"
    # Исходный список не переставляется на месте: вызов ЧИСТЫЙ.
    assert [t["peer_user_id"] for t in rows] == [1, 2, 3]


def test_срез_ждущих_переворачивает_общий_порядок():
    fleet = [
        {"peer_user_id": 1, "peer_name": "Свежий", "account_id": 7,
         "last_at": dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5),
         "last_text": "привет", "unread": 1, "total": 1, "last_direction": "in"},
        {"peer_user_id": 2, "peer_name": "Забытый", "account_id": 7,
         "last_at": dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=30),
         "last_text": "сколько стоит", "unread": 1, "total": 1, "last_direction": "in"},
    ]
    everyone = unified_inbox.merge_threads(fleet=fleet)
    waiting = unified_inbox.merge_threads(fleet=fleet, only_waiting=True)
    assert [t["peer_user_id"] for t in everyone] == [1, 2], "общий список — свежие сверху"
    assert [t["peer_user_id"] for t in waiting] == [2, 1], "срез ждущих — дольше всех сверху"


def test_экран_говорит_про_порядок_и_метит_забытых():
    body = SCREEN.read_text(encoding="utf-8")
    # Порядок под «Ждут ответа» теперь в три группы (дольше суток, деньги в
    # словах, остальные), и подсказка говорит это словами.
    assert "Сверху те, кто ждёт " in body and "Внутри групп первым тот, кто ждёт дольше." in body, (
        "порядок надо сказать словом")
    assert "_ibOverday" in body and "24 * 3600 * 1000" in body, "сутки ожидания — отдельная метка"
    assert "🔥" in body


def test_подпись_плитки_говорит_про_старшего():
    body = SCREEN.read_text(encoding="utf-8")
    assert "_ibWaitingBadge" in body, "подпись плитки считается отдельной функцией"
    # Нет времени старшего — приписки нет вовсе, а не «старший неизвестно когда».
    assert "if (!at || (Date.now() - at) < 24 * 3600 * 1000) return out;" in body
    assert "' · старший '" in body
    # Запрос за ждущими берёт одного, и это именно старший — иначе подпись врёт.
    assert "/api/miniapp/inbox?waiting=1&limit=1" in body


def test_срез_дольше_суток_точный_а_не_по_странице():
    now = dt.datetime.now(dt.timezone.utc)
    rows = [_t(1, 0.5), _t(2, 25), _t(3, 48)]
    hot = unified_inbox.overday_only(rows, now=now)
    assert [t["peer_user_id"] for t in hot] == [2, 3], "сутки считаются от времени письма"
    # Ровно сутки — уже «дольше суток»: граница не теряет человека.
    assert unified_inbox.overday_only([_t(4, 24.001)], now=now)
    assert not unified_inbox.overday_only([_t(5, 23.9)], now=now)
    # Вызов чистый: исходный список не трогаем.
    assert len(rows) == 3


def test_экран_показывает_срез_только_когда_горящие_есть():
    body = SCREEN.read_text(encoding="utf-8")
    assert "inboxOverday(" in body and "overday=1" in body
    # Кнопка, отбирающая ноль, выглядит сломанной.
    # Флаг чипа называется _ibOverdayOnly: имя _ibOverday занято функцией метки,
    # и одноимённая переменная затирала её (2876b2bc4, «Входящие падали»).
    assert "Number(d.overday) > 0 || _ibOverdayOnly)" in body
    # Вне вкладки ждущих срок ожидания не считается вовсе.
    assert "if (!waitingOnly) _ibOverdayOnly = false;" in body
    # Под срезом «пусто» — не «все ответили».
    assert "Дольше суток никто не ждёт" in body
    src = (ROOT / "services" / "unified_inbox.py").read_text(encoding="utf-8")
    assert "only_overday" in src and "OVERDAY_HOURS = 24" in src
    crm = (ROOT / "services" / "mini_app_crm.py").read_text(encoding="utf-8")
    assert 'request.query.get("overday")' in crm


def test_внутри_переписки_видно_сколько_человек_ждёт():
    now = dt.datetime.now(dt.timezone.utc)

    def msg(hours_ago, direction):
        return {"at": now - dt.timedelta(hours=hours_ago), "direction": direction}

    # Последним писал человек — он и ждёт, со СВОЕЙ последней реплики.
    w = unified_inbox.waiting_for([msg(9, "in"), msg(3, "in")], now=now)
    assert w and w["hours"] == 3 and w["overday"] is False

    # Последними писали мы: ждать нечего, строки быть не должно.
    assert unified_inbox.waiting_for([msg(9, "in"), msg(1, "out")], now=now) is None
    assert unified_inbox.waiting_for([], now=now) is None

    # Дольше суток — то же, что в списке: ровно сутки уже горят.
    assert unified_inbox.waiting_for([msg(24.001, "in")], now=now)["overday"] is True
    assert unified_inbox.waiting_for([msg(23.9, "in")], now=now)["overday"] is False

    # Порядок ленты не важен: берём самую позднюю реплику, а не последнюю в списке.
    late = unified_inbox.waiting_for([msg(2, "in"), msg(30, "in")], now=now)
    assert late["hours"] == 2

    # Реплика без времени ленту не ломает и ожиданием не считается.
    assert unified_inbox.waiting_for([{"at": None, "direction": "in"}], now=now) is None


def test_экран_переписки_рисует_срок_ожидания():
    body = SCREEN.read_text(encoding="utf-8")
    assert "_ibWaitLine(d.waiting)" in body, "срок ожидания рисуется над перепиской"
    assert "Ждёт ответа " in body
    # Пусто вместо строки, когда ждать нечего: иначе «Ждёт ответа 0 мин».
    assert "if (!w) return '';" in body
    src = (ROOT / "services" / "unified_inbox.py").read_text(encoding="utf-8")
    assert '"waiting": waiting_for(msgs)' in src, "ручка переписки отдаёт срок ожидания"


def test_время_реплики_строкой_не_роняет_переписку():
    """История бота-продавца хранится в JSON, и время там — строка.

    Считать «сколько ждёт» прямо по ней нельзя: datetime минус строка роняет
    ручку переписки целиком, а с ней и подсказку «следующий шаг» (27.12.2026).
    """
    now = dt.datetime.now(dt.timezone.utc)
    iso = (now - dt.timedelta(hours=5)).isoformat()
    w = unified_inbox.waiting_for([{"at": iso, "direction": "in"}], now=now)
    assert w and w["hours"] == 5
    # С «Z» на конце — тоже время, а не мусор.
    zulu = (now - dt.timedelta(hours=2)).replace(microsecond=0, tzinfo=None).isoformat() + "Z"
    assert unified_inbox.waiting_for([{"at": zulu, "direction": "in"}], now=now)["hours"] == 2
    # Непонятная строка ожиданием не считается и ленту не роняет.
    assert unified_inbox.waiting_for([{"at": "позавчера", "direction": "in"}], now=now) is None
    # Строка и datetime в одной ленте сравниваются, а не падают.
    mixed = unified_inbox.waiting_for(
        [{"at": now - dt.timedelta(hours=9), "direction": "in"}, {"at": iso, "direction": "in"}],
        now=now)
    assert mixed["hours"] == 5
