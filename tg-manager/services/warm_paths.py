"""Тёплые пути: первый контакт — с аккаунта, у которого есть общий чат с целью.

Почему это другой подход. Холодное ЛС от незнакомца банится и получает жалобы в
разы чаще, чем сообщение от человека, с которым есть общий чат: получатель видит
«писал кто-то из моей группы», а не «пишет чужак». Телеграм это учитывает —
пересечение по чату снижает и репорты, и автоматические ограничения.

Где взять общий чат НАДЁЖНО, без обращений к Telegram. Аудитория собрана
парсером из конкретной группы (parsed_audiences.parse_run_id → parser_runs).
Чтобы спарсить участников группы, аккаунт должен был САМ в ней состоять — значит
этот аккаунт гарантированно co-member каждой цели из этого прогона. Он и есть
тёплый отправитель: ставим его первым в ротацию.

Сознательно узко: тёплый путь считаем только для аудитории из ОДНОГО прогона
парсера (target_id>0). Для «всех прогонов» источники смешаны, и аккаунт,
собравший группу A, не co-member целей из группы B — выдавать его за тёплого
было бы ложью.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


async def warm_accounts(pool, owner_id: int, account_ids,
                        target_type: str, target_id) -> set[int]:
    """Аккаунты среди переданных, у которых есть общий чат с целями кампании.

    Надёжный сигнал — аккаунт, собравший парсером источник аудитории: он был в
    группе, а значит co-member целей. Пусто при любом сомнении (другой тип
    аудитории, смешанные источники, сбой): тёплый путь не имеет права молча
    выдавать холодный аккаунт за тёплый.
    """
    ids = [int(a) for a in (account_ids or [])]
    if not ids or target_type != "parsed_audience":
        return set()
    try:
        run_id = int(target_id or 0)
    except (TypeError, ValueError):
        return set()
    if run_id <= 0:
        # Смешанные источники — честного тёплого набора нет.
        return set()
    try:
        rows = await pool.fetch(
            "SELECT DISTINCT account_id FROM parser_runs "
            "WHERE owner_id=$1 AND id=$2 AND account_id = ANY($3::bigint[]) "
            "AND account_id IS NOT NULL",
            int(owner_id), run_id, ids)
    except Exception:
        log.warning("warm_paths: источник аудитории не прочитался owner=%s run=%s",
                    owner_id, run_id, exc_info=True)
        return set()
    return {int(r["account_id"]) for r in rows}


def order_warm_first(acc_cycle: list, warm: set[int]) -> list:
    """Поставить тёплые аккаунты в начало ротации, порядок внутри групп сохранив.

    Устойчивая сортировка: холодные не перемешиваются между собой — у них своя
    очередь по возрасту/истории, выставленная выше. Так первые цели (самые
    ценные) получают первый контакт от co-member, а не от чужака.
    """
    if not warm:
        return acc_cycle
    warm_part = [a for a in acc_cycle if int(a["id"]) in warm]
    cold_part = [a for a in acc_cycle if int(a["id"]) not in warm]
    return warm_part + cold_part
