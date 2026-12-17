"""手动同步和日结共用的行情同步流程。"""

from datetime import datetime

from django.contrib.auth.models import User
from django.utils import timezone

from market_data.calendar import SHANGHAI
from portfolio.domain.exposure import holding_intervals
from preferences.models import UserPreferences
from quote_sync.fx import fx_days, sync_fx
from quote_sync.models import QuoteSyncState
from quote_sync.prices import outstanding_price_failures, sync_prices
from quote_sync.results import Batch, QuoteSyncResult
from snapshots.repairs import repair_stored_quotes


def sync_quotes(
    user: User, *, as_of: datetime | None = None, manual: bool = True
) -> QuoteSyncResult:
    """Sync enabled sources, including FX for foreign positions and scheduled debits."""
    as_of = timezone.localtime(as_of or timezone.now(), SHANGHAI)
    state, _ = QuoteSyncState.objects.get_or_create(user=user)
    preferences = UserPreferences.for_user(user)
    day = as_of.date()
    enabled = preferences.price_sync_enabled or preferences.fx_sync_enabled
    held = holding_intervals(user, day) if enabled else {}
    if enabled:
        repair_stored_quotes(user, day)
    price = sync_prices(user, as_of, held) if preferences.price_sync_enabled else Batch()
    fx = (
        sync_fx(fx_days(user, held, as_of, manual=manual))
        if preferences.fx_sync_enabled
        else Batch()
    )
    # A newly stored mark may retire older alternative dates or restore another
    # source's baseline. Keep only omissions that still affect a held range or snapshot.
    if price.failures or fx.failures:
        repair_stored_quotes(user, day)
        if price.failures:
            price.failures = outstanding_price_failures(user, as_of, held, price.failures)
        if fx.failures:
            needed_fx = {d.isoformat() for d in fx_days(user, held, as_of, manual=manual)}
            fx.failures = [f for f in fx.failures if f["date"] in needed_fx]
    finished = timezone.now()
    fields: dict[str, object] = {
        "last_sync_failures": price.failures + fx.failures,
        "updated_at": finished,
    }
    if price.updated:
        fields["price_synced_at"] = finished
    if fx.updated:
        fields["fx_synced_at"] = finished
    # A book can be cleared during a network request. Never recreate a deleted
    # state or apply an old result to the replacement row for the same owner.
    QuoteSyncState.objects.filter(pk=state.pk).update(**fields)
    return {
        "price": {**price.counts(), "failures": price.failures},
        "fx": fx.counts(),
        "as_of": as_of.isoformat(),
    }
