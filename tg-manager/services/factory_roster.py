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


# Only the uncomplicated, private Mini App channel/chat form participates.
# In particular, do not extend this execution policy to public names, discovery,
# content, promotions, invites, or engagement operations.
_PRIVATE_BATCH_FIELDS = frozenset({
    "account_ids", "title", "about", "channel_count", "name_mode", "is_group",
    "username_template", "first_post", "pin_first_post", "seed_count", "engage_count",
})
_PRIVATE_BATCH_EFFECTS = (
    "username_template", "first_post", "pin_first_post", "seed_count", "engage_count",
)
PRIVATE_ROSTER_VERSION_KEY = "_confirmed_private_roster_v1"


def is_private_roster_candidate(params: dict) -> bool:
    ids = params.get("account_ids")
    return (not (params.keys() - _PRIVATE_BATCH_FIELDS)
            and isinstance(ids, list) and len(ids) > 1
            and params.get("name_mode") in ("num", "acc", "none")
            and not any(params.get(field) for field in _PRIVATE_BATCH_EFFECTS))
