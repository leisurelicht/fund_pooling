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
from quote_sync.results import Batch, QuoteSyncResult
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
    state, _ = QuoteSyncState.objects.get_or_create(user=user)
    preferences = UserPreferences.for_user(user)
    scope = SyncScope(preferences.price_sync_enabled, preferences.fx_sync_enabled, manual=manual)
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
    # A newly stored mark may retire older alternative dates or restore another
    # source's baseline. Keep only omissions that still affect a held range or snapshot.
    if price.failures or fx.failures:
        repair_stored_quotes(user, day)
        if price.failures:
            price.failures = outstanding_price_failures(user, as_of, held, price.failures, period)
        if fx.failures:
            needed_fx = {
                d.isoformat()
                for d in fx_days(user, held, as_of, manual=scope.manual, period=period)
            }
            fx.failures = [f for f in fx.failures if f["date"] in needed_fx]
    _record_sync(state, price, fx, scoped=period is not None)
    return {
        "price": {**price.counts(), "failures": price.failures},
        "fx": fx.counts(),
        "as_of": as_of.isoformat(),
    }


@transaction.atomic
def _record_sync(state: QuoteSyncState, price: Batch, fx: Batch, *, scoped: bool) -> None:
    # Only replace failures for the source dates targeted by this replay. Read
    # the latest list because a manual sync may have finished during the fetch.
    failures = price.failures + fx.failures
    if scoped:
        requested = price.requested | fx.requested
        if not requested:
            return
        current = QuoteSyncState.objects.select_for_update().filter(pk=state.pk).first()
        if current is None:
            return
        failures += [
            f
            for f in current.last_sync_failures
            if (f["code"], f["kind"], f["date"]) not in requested
        ]
    finished = timezone.now()
    fields: dict[str, object] = {
        "last_sync_failures": failures,
        "updated_at": finished,
    }
    if price.updated:
        fields["price_synced_at"] = finished
    if fx.updated:
        fields["fx_synced_at"] = finished
    # A book can be cleared during a network request. Never recreate a deleted
    # state or apply an old result to the replacement row for the same owner.
    QuoteSyncState.objects.filter(pk=state.pk).update(**fields)
