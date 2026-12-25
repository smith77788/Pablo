"""Short-lived immutable reviews for destructive bot account cleanup."""

from dataclasses import dataclass
from secrets import randbits
from time import monotonic


@dataclass(frozen=True, slots=True)
class CleanupRow:
    account_id: int
    health_revision: int
    transaction: str
    physical_row: str

    @classmethod
    def from_record(cls, row):
        return cls(row["id"], row["health_state_revision"], row["row_tx"], row["row_location"])

    def scope_args(self, owner: int) -> tuple:
        return owner, self.account_id, self.health_revision, self.transaction, self.physical_row


@dataclass(frozen=True, slots=True)
class CleanupReview:
    origin: tuple[int, int, int, int]  # bot, owner, chat, message
    kind: str
    rows: tuple[CleanupRow, ...]
    deadline: float


class CleanupReviews:
    """Process-local one-time receipts. Restart or another replica fails closed."""

    def __init__(self, clock=monotonic):
        self._clock = clock
        self._pending: dict[int, CleanupReview] = {}

    def invalidate(self, origin) -> None:
        now = self._clock()
        for nonce, entry in list(self._pending.items()):
            if entry.origin == origin or entry.deadline <= now:
                del self._pending[nonce]

    def stage(self, origin, kind, rows) -> int:
        self.invalidate(origin)
        if not 0 < len(rows) <= 15:
            raise ValueError("invalid cleanup batch")
        if len(self._pending) >= 512:
            del self._pending[next(iter(self._pending))]
        nonce = randbits(63)
        while not nonce or nonce in self._pending:
            nonce = randbits(63)
        self._pending[nonce] = CleanupReview(origin, kind, tuple(rows), self._clock() + 180)
        return nonce

    def fresh(self, review: CleanupReview) -> bool:
        return review.deadline > self._clock()

    def take(self, nonce: int, origin, kind=None) -> CleanupReview | None:
        entry = self._pending.get(nonce)
        if not entry or entry.origin != origin or (kind is not None and entry.kind != kind):
            return None
        # No await between lookup and removal. A duplicate callback loses.
        del self._pending[nonce]
        return entry if self.fresh(entry) else None


def verified_expiry(result: dict) -> bool:
    return (result.get("status") == "session_expired" and result.get("typed_auth_expiry") is True
            and not result.get("session_busy"))


# The worker claims this same row via UPDATE; a concurrent pending UPDATE must
# be rechecked after waiting. Neither snapshot nor deletion receipt returns a
# session blob, proxy credentials, or any other transport material.
IDLE = """in_operation IS NOT TRUE AND (op_lease_until IS NULL OR op_lease_until < statement_timestamp())"""
ROW_SCOPE = f"""owner_id=$1 AND id=$2 AND health_state_revision=$3
  AND xmin::text=$4 AND ctid::text=$5 AND {IDLE}"""
