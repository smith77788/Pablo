"""Мёртвый дедуп «уже вступленных групп» читался fail-open и ждал вызова.

`niche_searcher.get_joined_group_ids` возвращала множество групп, в которых
аккаунты владельца уже состоят, а на сбое базы — ПУСТОЕ множество. Пустое
множество здесь означает «нигде не состоим», то есть ровно тот отказ, который
в этом продукте уже стоил повторного промо-поста: Growth Agent на пустом
списке заново ищет те же группы, вступление проходит как already_member, и
сообщение уходит второй раз с того же аккаунта (разбор — в CLAUDE.md,
«дедуп необратимого действия читается строго»).

Звал её НИКТО. Это и есть опасная форма мёртвого кода: агент, подключающий
дедуп к новому прогону, выбирает функцию по имени и подписи, а не по тому,
кого уже зовут. Поэтому функция удалена, а не оставлена «на будущее».

Тест держит границу: вернуть такую функцию можно только со строгим чтением.
"""
import pathlib
import re

_ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = (_ROOT / "services" / "niche_searcher.py").read_text(encoding="utf-8")


def test_the_dead_helper_is_gone():
    assert "get_joined_group_ids" not in SRC


def test_no_dedup_read_in_this_module_fails_open():
    """Любая будущая функция, читающая «где мы уже были», обязана падать.

    Измеритель смотрит на то, что видно: `except` вокруг чтения
    `managed_channels` / `niche_growth_targets`, который возвращает пустое
    множество или список.
    """
    bad = []
    for m in re.finditer(r"\nasync def (\w+)\(", SRC):
        name = m.group(1)
        nxt = SRC.find("\nasync def ", m.end())
        body = SRC[m.start():nxt if nxt > 0 else len(SRC)]
        if not re.search(r"managed_channels|niche_growth_targets", body):
            continue
        if re.search(r"except[^\n]*:\s*(#[^\n]*\n\s*)*(log[^\n]*\n\s*)?return (set\(\)|\[\])", body):
            bad.append(name)
    assert not bad, (
        "дедуп читается fail-open — пустой ответ означает «мы нигде не были» "
        f"и стоит второго сообщения живым людям: {bad}")


def test_the_measurer_sees_a_planted_example():
    """Пробник: заведомо дырявая форма детектором ловится."""
    planted = (
        "\nasync def _probe(pool):\n"
        "    try:\n"
        "        rows = await pool.fetch('SELECT 1 FROM managed_channels')\n"
        "    except Exception:\n"
        "        return set()\n"
        "    return rows\n"
    )
    assert re.search(
        r"except[^\n]*:\s*(#[^\n]*\n\s*)*(log[^\n]*\n\s*)?return (set\(\)|\[\])",
        planted)
