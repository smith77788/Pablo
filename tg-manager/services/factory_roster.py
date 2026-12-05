"""Strict IDs from the multi-account Factory form, with no silent substitutions."""


def parse_factory_roster(raw: object) -> list[int]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 200:
        raise ValueError("Выберите от 1 до 200 аккаунтов")
    if any(type(value) not in (str, int) or not str(value).isascii() or not str(value).isdigit()
           or len(str(value)) > 19 or not 0 < int(value) < 2**63 for value in raw):
        raise ValueError("Проверьте список выбранных аккаунтов")
    ids = [int(value) for value in raw]
    if len(ids) != len(set(ids)):
        raise ValueError("Каждый аккаунт можно выбрать только один раз")
    return ids


def selected_factory_roster(requested: list[int], rows) -> list[int]:
    available = {int(row["id"]) for row in rows or ()}
    if available != set(requested):
        raise ValueError("Часть выбранных аккаунтов недоступна. Обновите список и подтвердите заново.")
    # Both ordered username planning and retries use the owner's original order.
    return requested
