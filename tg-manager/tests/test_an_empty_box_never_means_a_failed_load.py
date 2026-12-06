"""Сбой загрузки не стирает блок: пустота читается как «данных нет».

РАЗРЫВ. Шесть мест мини-аппа на ошибке запроса писали в свой контейнер пустую
строку. Для владельца это не «не загрузилось», а ответ по существу — и ответ
неверный:

* подпись «Модели разогрева» (`cwAiStatus`) — пустота читалась как «ИИ
  подключён», а разогрев без ИИ в чат заходит и ничего не пишет;
* права в чате перед массовым инвайтом (`checkInviteRights`) — пустота
  читалась как «права в порядке», и флот шёл приглашать без админа: аккаунты
  вступают, пригласить не могут, а Telegram видит заход толпы;
* автопостинг канала (`loadChAutoposts`) — пустота читалась как «не
  настроен», то есть подталкивала настроить цепочку ВТОРОЙ раз;
* результат проверки на недоступные ресурсы (`loadDeadEntities`) — то, из-за
  чего экран и открывают;
* сводка переписок архива (`loadVaultAnalytics`) и советы экосистемы
  (`ecoLoadRecs`) — пустота вместо «не загрузилось».

ПОЧЕМУ ХРАПОВИК, А НЕ СПИСОК ИМЁН. Класс воспроизводится каждым новым
экраном: `catch` пишет `innerHTML = ''`, экран выглядит рабочим, и сторожа у
этого не было. Поэтому ниже считается ЧИСЛО таких мест, и оно только
убывает. Имена шести починенных проверяются отдельно — чтобы правка не
«вернулась» вместе с новым местом в зачёт.

Детектор смотрит только функции, которые ХОДЯТ НА СЕРВЕР (`api(`): затереть
блок в ответ на ошибку разбора или на закрытый диалог — не ложь.
"""
from __future__ import annotations

import re

from tests.miniapp_source import js_function, js_functions

_BLANK = re.compile(r"""(?:innerHTML|textContent|innerText)\s*=\s*(?:''|"")\s*;""")
# Затереть блок и СРАЗУ написать в него причину — не ложь: так делают три
# места, и детектор обязан их пропускать, иначе храповик встанет на
# здоровом коде. Комментарии из тела вырезаются до проверки: в одном из
# шести мест слово «недоступна» стояло именно в комментарии, то есть
# объясняло молчание, а не сообщало о нём владельцу.
_HONEST = re.compile(r"errRu\(|errHtml\(|toast\(|Не удалось|не удалось|⚠")
_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def _blanking_catches(extra: str = "") -> list[str]:
    found: list[str] = []
    items = list(js_functions().items())
    if extra:
        items.append(("__пробник__", extra))
    for name, src in items:
        if "api(" not in src:
            continue
        for m in re.finditer(r"catch\s*\((?:[A-Za-z_$][\w$]*)?\)\s*\{", src):
            i = src.index("{", m.start())
            depth, j = 0, i
            while j < len(src):
                if src[j] == "{":
                    depth += 1
                elif src[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            body = _COMMENT.sub("", src[i + 1:j])
            if _BLANK.search(body) and not _HONEST.search(body):
                found.append(name)
    return found


# Шесть мест закрыты 06.12.2026; остаток — не ложь по смыслу (пустой блок там
# и означает «нечего показывать»), но планка только опускается.
BASELINE = 0


def test_the_number_of_blanking_catches_only_goes_down():
    found = _blanking_catches()
    assert len(found) <= BASELINE, (
        "появилось место, где сбой загрузки стирает блок — для владельца это "
        f"ответ «данных нет», а не «не загрузилось»: {sorted(set(found))}")


def test_the_baseline_is_not_stale():
    found = _blanking_catches()
    assert len(found) == BASELINE, (
        f"планку пора опустить до {len(found)}: {sorted(set(found))}")


def test_the_measurer_sees_a_known_unhealthy_case():
    probe = """async function probe(){
      const box = document.getElementById('x');
      try { box.innerHTML = await api('/api/miniapp/x'); }
      catch (e) { box.innerHTML = ''; }
    }"""
    assert "__пробник__" in _blanking_catches(probe), (
        "детектор не видит заведомо больной пример — чинить надо его, а не код")


def test_the_measurer_does_not_flag_an_honest_catch():
    probe = """async function probe(){
      const box = document.getElementById('x');
      try { box.innerHTML = await api('/api/miniapp/x'); }
      catch (e) { box.innerHTML = errHtml(errRu(e, 'не вышло'), retryCall('probe')); }
    }"""
    assert "__пробник__" not in _blanking_catches(probe), (
        "детектор считает ложью честный блок ошибки")


def test_the_six_fixed_places_say_what_happened():
    for name, must in (
        ("cwAiStatus", "cwAiStatus()"),
        ("ecoLoadRecs", "ecoLoadRecs"),
        ("loadVaultAnalytics", "loadVaultAnalytics"),
        ("checkInviteRights", "checkInviteRights()"),
        ("loadChAutoposts", "loadChAutoposts"),
        ("loadDeadEntities", "loadDeadEntities"),
    ):
        body = js_function(name)
        assert body, f"функция {name} исчезла — измеритель смотрит в пустоту"
        tail = body[body.rindex("catch"):]
        assert "errRu(" in tail, (
            f"{name}: сбой снова без причины — владелец не узнает, что чинить")
        assert must in tail, f"{name}: повторить запрос нечем"


def test_the_invite_rights_warning_does_not_pretend_to_block_the_launch():
    """Проверка прав — не предохранитель, и обещать блокировку она не должна."""
    body = js_function("checkInviteRights")
    tail = body[body.rindex("catch"):]
    assert "не заблокирован" in tail, (
        "предупреждение должно сказать, что запуск возможен: иначе владелец "
        "решит, что операция уже остановлена, и не станет искать админа")
