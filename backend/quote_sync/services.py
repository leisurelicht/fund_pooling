"""手动同步、日结和历史快照补算共用的行情同步流程。"""

from dataclasses import dataclass
from datetime import datetime

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from accounts.locks import locked_book
from market_data.calendar import SHANGHAI
from portfolio.domain.exposure import holding_intervals
from preferences.models import UserPreferences
from quote_sync.fx import fx_days, sync_fx
from quote_sync.models import QuoteSyncState
from quote_sync.prices import outstanding_price_failures, sync_prices
from quote_sync.results import Batch, Failure, QuoteSyncResult
from snapshots.locks import lock_snapshot_book
from snapshots.quote_gaps import SnapshotRange, pending_sources
from snapshots.repairs import repair_stored_quotes


@dataclass(frozen=True)
class SyncScope:
    """Enabled sources and, for a replay, the only snapshot dates to request."""

    price: bool
    fx: bool
    manual: bool = False
    period: SnapshotRange | None = None


def _snapshot_scope(user: User, period: SnapshotRange) -> SyncScope | None:
    price, fx = pending_sources(user.pk, period)
    if not (price or fx):
        return None
    preferences = UserPreferences.for_user(user)
    price = price and preferences.price_sync_enabled
    fx = fx and preferences.fx_sync_enabled
    return SyncScope(price, fx, period=period) if price or fx else None


def needs_snapshot_sync(user: User, period: SnapshotRange) -> bool:
    """Decide whether a completed replay needs a background quote pass."""
    return _snapshot_scope(user, period) is not None


def sync_snapshot_quotes(user: User, period: SnapshotRange) -> None:
    """Recheck gaps and switches after commit, releasing the book before network I/O."""
    with locked_book(user.pk):
        scope = _snapshot_scope(user, period)
        if scope is None:
            return
        state, _ = QuoteSyncState.objects.get_or_create(user=user)
    _sync(user, state, timezone.now(), scope)


def sync_quotes(
    user: User, *, as_of: datetime | None = None, manual: bool = True
) -> QuoteSyncResult:
    """Sync enabled sources, including FX for foreign positions and scheduled debits."""
    # Match snapshot sync and clearing: own the book before inserting the unique
    # state row, including through the deferred user FK check at commit.
    with locked_book(user.pk):
        state, _ = QuoteSyncState.objects.get_or_create(user=user)
        preferences = UserPreferences.for_user(user)
        scope = SyncScope(
            preferences.price_sync_enabled, preferences.fx_sync_enabled, manual=manual
        )
    return _sync(user, state, as_of or timezone.now(), scope)


def _sync(user: User, state: QuoteSyncState, as_of: datetime, scope: SyncScope) -> QuoteSyncResult:
    as_of = timezone.localtime(as_of, SHANGHAI)
    day = as_of.date()
    period = scope.period
    enabled = scope.price or scope.fx
    held = holding_intervals(user, day) if enabled and period is None else {}
    if enabled:
        repair_stored_quotes(user, day)
    price = sync_prices(user, as_of, held, period) if scope.price else Batch()
    fx = (
        sync_fx(fx_days(user, held, as_of, manual=scope.manual, period=period))
        if scope.fx
        else Batch()
    )
    # Repairs take the exclusive market lock. Finish them before entering the
    # shared market/book section that verifies and publishes the result.
    if price.failures or fx.failures:
        repair_stored_quotes(user, day)
    _record_sync(state, price, fx, as_of, scope)
    return {
        "price": {**price.counts(), "failures": price.failures},
        "fx": fx.counts(),
        "as_of": as_of.isoformat(),
    }


def _recheck_failures(
    user: User, price: Batch, fx: Batch, as_of: datetime, scope: SyncScope
) -> None:
    """Re-read local obligations after any concurrent repair, settlement or ledger edit."""
    if not (price.failures or fx.failures):
        return
    held = holding_intervals(user, as_of.date()) if scope.period is None else {}
    if price.failures:
        price.failures = outstanding_price_failures(user, as_of, held, price.failures, scope.period)
    if fx.failures:
        needed = fx_days(user, held, as_of, manual=scope.manual, period=scope.period)
        needed_dates = {day.isoformat() for day in needed}
        fx.failures = [f for f in fx.failures if f["date"] in needed_dates]


def _other_failures(
    state: QuoteSyncState, current: QuoteSyncState, price: Batch, fx: Batch, scope: SyncScope
) -> list[Failure]:
    """Keep independent results out of this request's own counts and response."""
    if not current.last_sync_failures:
        return []
    # Only a full sync with no intervening publication can replace the list.
    if scope.period is None and current.revision == state.revision:
        return []
    reported = {(f["code"], f["kind"], f["date"]) for f in price.failures + fx.failures}
    untouched: list[Failure] = []
    prices, rates = Batch(), Batch()
    for entry in current.last_sync_failures:
        key = (entry["code"], entry["kind"], entry["date"])
        if key in reported:
            continue
        if scope.period and key not in price.requested and key not in fx.requested:
            untouched.append(entry)
            continue
        # A fallback requested by a replay can be required by a different close.
        # Check the whole book before retiring it or a concurrent sync's result.
        source = rates if entry["kind"] == "fx" else prices
        source.failures.append(entry)
    _recheck_failures(
        state.user,
        prices,
        rates,
        timezone.localtime(current.updated_at, SHANGHAI),
        SyncScope(price=True, fx=True, manual=True),
    )
    return untouched + prices.failures + rates.failures


@transaction.atomic
def _record_sync(
    state: QuoteSyncState, price: Batch, fx: Batch, as_of: datetime, scope: SyncScope
) -> None:
    """Publish against one locked version of the market, the book and the original state."""
    if scope.period and not (price.requested or fx.requested):
        return
    lock_snapshot_book(state.user)
    current = QuoteSyncState.objects.select_for_update().filter(pk=state.pk).first()
    if current is None:  # The book was cleared during the fetch, possibly recreated since.
        return
    _recheck_failures(state.user, price, fx, as_of, scope)
    failures = price.failures + fx.failures + _other_failures(state, current, price, fx, scope)
    finished = timezone.now()
    # Increment the locked row even when the failure list did not change.
    # The version captured before the download may already be out of date.
    fields: dict[str, object] = {
        "last_sync_failures": failures,
        "updated_at": finished,
        "revision": current.revision + 1,
    }
    if price.updated:
        fields["price_synced_at"] = finished
    if fx.updated:
        fields["fx_synced_at"] = finished
    QuoteSyncState.objects.filter(pk=state.pk).update(**fields)
