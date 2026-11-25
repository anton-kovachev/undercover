"""A persisted circuit breaker that pauses new work during an outage."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from backend.database import Database
from backend.models import BreakerAdmission, BreakerState

FAILURE_THRESHOLD = 3
COOLDOWN_SECONDS = 60
CATEGORIES = ("backend", "model")

Category = Literal["backend", "model"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class BreakerRepository:
    """Counts consecutive failures per dependency and gates new work."""

    def __init__(
        self,
        db: Database,
        clock: Callable[[], datetime] = _utc_now,
        threshold: int = FAILURE_THRESHOLD,
        cooldown_seconds: int = COOLDOWN_SECONDS,
    ) -> None:
        self._db = db
        self._clock = clock
        self._threshold = threshold
        self._cooldown = timedelta(seconds=cooldown_seconds)

    def list(self) -> list[BreakerState]:
        """Return the state of every dependency's breaker."""
        return [self.get(category) for category in CATEGORIES]

    def get(self, category: Category) -> BreakerState:
        """Return one breaker, closed when it has never recorded a failure."""
        row = self._db.fetch_one(
            "SELECT * FROM circuit_breakers WHERE category = ?", (category,)
        )
        if row is None:
            return BreakerState(
                category=category,
                state="closed",
                consecutive_failures=0,
                opened_at=None,
                reason=None,
                retry_after=None,
            )
        opened_at = row["opened_at"]
        retry_after = (
            (datetime.fromisoformat(opened_at) + self._cooldown).isoformat(
                timespec="seconds"
            )
            if opened_at and row["state"] != "closed"
            else None
        )
        return BreakerState(
            category=category,
            state=cast("Literal['closed', 'open', 'half_open']", row["state"]),
            consecutive_failures=int(row["consecutive_failures"]),
            opened_at=opened_at,
            reason=row["reason"],
            retry_after=retry_after,
        )

    def admit(self, category: Category) -> BreakerAdmission:
        """Allow work when closed, or exactly one probe once the cooldown passed."""
        with self._db.transaction():
            current = self.get(category)
            if current.state == "closed":
                return BreakerAdmission(allowed=True, probe=False, breaker=current)
            # A half-open probe that never reported back is retried after a cooldown.
            if current.retry_after is not None and self._clock() >= (
                datetime.fromisoformat(current.retry_after)
            ):
                self._save(category, "half_open", current, probe=True)
                return BreakerAdmission(
                    allowed=True, probe=True, breaker=self.get(category)
                )
            return BreakerAdmission(allowed=False, probe=False, breaker=current)

    def record_failure(self, category: Category, reason: str) -> BreakerState:
        """Count a retryable failure; open at the threshold or on a failed probe."""
        with self._db.transaction():
            current = self.get(category)
            failures = current.consecutive_failures + 1
            if current.state == "half_open" or failures >= self._threshold:
                self._save(
                    category,
                    "open",
                    current,
                    failures=failures,
                    reason=reason,
                    opened=True,
                )
            else:
                self._save(
                    category, "closed", current, failures=failures, reason=reason
                )
        return self.get(category)

    def record_success(self, category: Category) -> BreakerState:
        """Close the breaker and forget earlier failures."""
        with self._db.transaction():
            self._save(category, "closed", self.get(category), failures=0, reason=None)
        return self.get(category)

    def _save(  # noqa: PLR0913
        self,
        category: Category,
        state: str,
        current: BreakerState,
        *,
        failures: int | None = None,
        reason: str | None = None,
        opened: bool = False,
        probe: bool = False,
    ) -> None:
        timestamp = self._clock().isoformat(timespec="seconds")
        if opened or probe:
            opened_at = timestamp
        elif state == "closed":
            opened_at = None
        else:
            opened_at = current.opened_at
        kept_reason = current.reason if probe else reason
        self._db.execute(
            "INSERT INTO circuit_breakers "
            "(category, state, consecutive_failures, opened_at, reason, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(category) DO UPDATE SET state = excluded.state, "
            "consecutive_failures = excluded.consecutive_failures, "
            "opened_at = excluded.opened_at, reason = excluded.reason, "
            "updated_at = excluded.updated_at",
            (
                category,
                state,
                current.consecutive_failures if failures is None else failures,
                opened_at,
                kept_reason,
                timestamp,
            ),
        )
