"""Поле, которое экран ОТПРАВЛЯЕТ в теле запроса, кто-то обязан читать.

Соседний сторож (`tests/test_a_sent_filter_is_a_read_filter.py`) закрывает
параметры в адресе — то, чем сужают список. У тела запроса этого не было, а
именно в теле едут настройки массовых операций: сколько постов под каждым
каналом, брать свежие или случайные, вступать ли в обсуждение, длина
комментария. Поле, которого никто не читает, — это переключатель, который
ничего не делает: операция честно запускается, в журнале «успех», а эффекта
нет. «Тихий успех» дороже отказа: отказ видно сразу.

Мерка читает ВСЕ `services/` и `bot/`, а не только слой ручек: настройки
разбирает общий помощник (`growth_agent_settings.comment_settings`), и
измеритель, который смотрит лишь на файл обработчика, объявил бы мёртвыми семь
живых полей ИИ-комментинга — тот же класс «код уехал в одно место, измеритель
остался смотреть на прежнюю форму», что в CLAUDE.md.

ОБРАТНЫЙ КОНТРОЛЬ (в тестах ниже): разбор ключей проверяется на заведомо
здоровом вызове (`mass_report` посылает ровно три поля, и ни одно из его
ЗНАЧЕНИЙ — `reportText`, `accIds` — ключом не считается), а на поддельном
вызове с несуществующим полем мерка обязана покраснеть.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent

_CALL = re.compile(
    r"api\(\s*'([^']*?/api/miniapp[^']*)'([^;]{0,400}?)JSON\.stringify\(\{(.{0,400}?)\}\)",
    re.S)
# Ключ объекта — имя, стоящее в НАЧАЛЕ записи: после `{` или `,`. Значение после
# двоеточия ключом не является, иначе «report_text: reportText» дало бы второй,
# несуществующий ключ `reportText` — на этом первая версия мерки и врала.
_KEY = re.compile(r"(?:^|[,{])\s*([A-Za-z_]\w*)\s*(?=[:,}]|$)")


def _front() -> str:
    app = ROOT / "mini_app"
    files = [app / "index.html", *sorted(app.glob("*.js")),
             *sorted((app / "screens").glob("*.js"))]
    return "\n".join(p.read_text(encoding="utf-8") for p in files)


def _server() -> str:
    parts = [p.read_text(encoding="utf-8") for p in sorted(ROOT.glob("services/**/*.py"))]
    parts += [p.read_text(encoding="utf-8") for p in sorted(ROOT.glob("bot/**/*.py"))]
    return "\n".join(parts)


def _body_fields(front: str) -> list[tuple[str, set[str]]]:
    out = []
    for m in _CALL.finditer(front):
        flat = re.sub(r"\s+", " ", m.group(3))
        keys = {k.group(1) for k in _KEY.finditer(flat)}
        if keys:
            out.append((m.group(1), keys))
    return out


def _unread(front: str, server: str) -> list[str]:
    bad = set()
    for path, keys in _body_fields(front):
        for k in sorted(keys):
            if re.search(r"""["']""" + re.escape(k) + r"""["']""", server):
                continue
            bad.add(f"{path}: {k}")
    return sorted(bad)


def test_the_key_parser_reads_a_known_healthy_call():
    """`mass_report` посылает пять полей; его значения ключами не считаются.

    14.12.2026, слияние с канонной веткой: к прежним четырём полям добавились
    `mode` и `msg_ids` — жалоба на КОНКРЕТНЫЕ сообщения, а не только на
    собеседника. Обе читаются на сервере (`services/mini_app_api.py`: `mode =
    "msg" if str(data.get("mode")) == "msg" else "peer"`, и `msg_ids` уезжает
    в параметры операции), то есть настоящее правило файла не нарушено —
    покраснел пробник, который пинит ТОЧНЫЙ набор полей. Набор здесь и должен
    быть точным: пробник сторожит сам разбор вызова, и «подросло на два поля»
    без проверки, что они читаются, — это как раз то, что файл запрещает.
    """
    fields = dict(_body_fields(_front()))
    keys = fields.get("/api/miniapp/mass_report")
    assert keys == {"target", "reason", "report_text", "account_ids",
                    "mode", "msg_ids"}, keys
    assert "reportText" not in (keys or set())
    assert "accIds" not in (keys or set())


def test_the_measure_reddens_on_a_field_nobody_reads():
    fake = ("api('/api/miniapp/mass_report', {method:'POST', body:JSON.stringify({"
            "target, no_such_switch_at_all: 1})})")
    assert any("no_such_switch_at_all" in b for b in _unread(fake, _server()))
    # И не краснеет на том же вызове без поддельного поля.
    ok = "api('/api/miniapp/mass_report', {method:'POST', body:JSON.stringify({target})})"
    assert not _unread(ok, _server())


def test_the_measure_reads_the_whole_server_not_only_the_handlers():
    """Настройки разбирает общий помощник — он тоже читатель."""
    helper = (ROOT / "services" / "growth_agent_settings.py").read_text(encoding="utf-8")
    assert "posts_per_channel" in helper, "помощник настроек больше не читает поля"
    # Слой ручек этих полей не упоминает — значит мерка, читающая только его,
    # объявила бы живые поля мёртвыми.
    handlers = "\n".join(p.read_text(encoding="utf-8")
                         for p in sorted(ROOT.glob("services/mini_app*.py")))
    assert "posts_per_channel" not in handlers
    assert not [b for b in _unread(_front(), _server()) if "ai_comment" in b]


def test_every_field_the_screen_sends_is_read_somewhere():
    bad = _unread(_front(), _server())
    assert not bad, (
        "экран отправляет поле, которого никто не читает: переключатель на "
        "экране есть, эффекта нет, а операция отвечает «успех» — тихий успех "
        "дороже отказа:\n    " + "\n    ".join(bad))
