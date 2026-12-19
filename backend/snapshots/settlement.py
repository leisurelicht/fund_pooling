"""每日结算与自动、手动重算，共用同一套锁与写入逻辑。"""

import datetime as dt
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import TypedDict

from django.contrib.auth.models import User
from django.db import DataError, connection, transaction
from django.utils import timezone

from market_data.calendar import ONE_DAY
from market_data.services.quotes import lock_market_data
from portfolio.domain.market_history import MarketHistory, load_market_history
from portfolio.domain.position import value_ledger
from portfolio.domain.valuation import settlement_cutoff
from snapshots.locks import lock_snapshot_book
from snapshots.models import DailySnapshot, DependencyScope
from snapshots.quote_uses import index_positions
from snapshots.repairs import dependent_returns, refresh_affected
from snapshots.returns import freeze_inputs, refresh_return, save_gaps
from transactions.domain.ledger import CENT, load_ledger, replay_ledger
from transactions.domain.ledger_orders import load_orders
from transactions.models import Transaction


@dataclass
class RangeInputs:
    """Immutable source rows shared only within one locked replay."""

    orders: list[Transaction]
    history: MarketHistory

    @classmethod
    def load(cls, user: User, start: dt.date, end: dt.date) -> "RangeInputs":
        """Read the book and its market data under the same repeatable-read snapshot."""
        orders = load_orders(user, end)
        assets = {order.asset_id: order.asset for order in orders}
        return cls(orders, load_market_history(assets, start, end))


def _write_snapshot(
    user: User,
    day: dt.date,
    previous: DailySnapshot | None,
    *,
    reprice_only: bool = False,
    inputs: RangeInputs | None = None,
) -> tuple[DailySnapshot, bool]:
    cutoff = settlement_cutoff(day)
    # Use closing disclosure rules even for an intraday preview, but reread
    # the ledger at the scheduled close before accepting it as a return base.
    pending_close = timezone.now() < cutoff
    ledger = replay_ledger(inputs.orders, day) if inputs else load_ledger(user, day)
    rows, totals = value_ledger(
        ledger, group="asset", as_of=cutoff, history=inputs.history if inputs else None
    )
    valuation = {
        "pending_close": pending_close,
        "total_market_value": totals.market_value,
        "remaining_cost": totals.remaining_cost,
        "holding_gain": totals.holding_gain,
        "realized_gain": totals.realized_gain,
        "in_transit": ledger.in_transit.quantize(CENT),
        "net_inflow": ledger.net_inflow.quantize(CENT),
        "missing_price": totals.missing_price,
        "missing_fx": totals.missing_fx,
        "valuation_inputs": totals.valuation_marks,
    }
    # A quote can change a hidden opening reference. Only a ledger or a manual
    # replay makes that date a regular close in the user's historical series.
    if not reprice_only:
        valuation["baseline_only"] = False
    snapshot, created = DailySnapshot.objects.select_for_update().get_or_create(
        user=user, date=day, defaults=valuation
    )
    # An identical replay should leave the browser's history revision unchanged.
    if not created and any(getattr(snapshot, name) != value for name, value in valuation.items()):
        for name, value in valuation.items():
            setattr(snapshot, name, value)
        snapshot.save(update_fields=[*valuation, "updated_at"])
    index_positions(snapshot, rows, totals.valuation_marks, created=created)
    save_gaps(snapshot, DependencyScope.VALUATION, totals.valuation_gaps)
    refresh_return(snapshot, previous, freeze_inputs(user, ledger, totals, previous))
    return snapshot, created


@transaction.atomic
def settle_day(user: User, day: dt.date, *, force: bool = False) -> bool:
    """Store valuation, frozen difference inputs and pending quotes in one transaction."""
    lock_snapshot_book(user)
    snapshots = DailySnapshot.objects.filter(user=user)
    existing = snapshots.filter(date=day).only("pending_close").first()
    if existing and not force:
        if not existing.pending_close or timezone.now() < settlement_cutoff(day):
            return False
    previous = snapshots.filter(date__lt=day, pending_close=False).order_by("-date").first()
    snap, _ = _write_snapshot(user, day, previous)
    _refresh_successors(snap)
    return True


def _refresh_successors(snap: DailySnapshot) -> None:
    """Only the return base changes outside the requested interval, never the next holdings."""
    if not snap.pending_close:
        refresh_affected(dict.fromkeys(dependent_returns(snap.user_id, snap.date), False))


class SkippedDay(TypedDict):
    """A date that could not be settled and its user-facing explanation."""

    date: dt.date
    reason: str


class RecalculateResult(TypedDict):
    """Outcome for every day in the confirmed interval."""

    recalculated: list[dt.date]
    skipped: list[SkippedDay]
    total: int


@contextmanager
def range_transaction(user: User) -> Iterator[None]:
    """Pin the read version *after* any competing settlement or quote batch commits."""
    # Lock acquisition itself takes an MVCC snapshot. On one REPEATABLE READ
    # connection, waiting for a quote batch could then miss both its price and
    # its chance to repair our dependencies. Keep the guards on a separate
    # short-lived connection until the replay commits. NO KEY UPDATE serializes
    # book writers while allowing the replay's own snapshot foreign keys.
    with closing(connection.copy()) as guard:
        guard.set_autocommit(False)
        lock_market_data(writing=False, database=guard)
        with guard.cursor() as cursor:
            cursor.execute("SELECT id FROM auth_user WHERE id = %s FOR NO KEY UPDATE", [user.pk])
        with transaction.atomic(durable=True):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            yield


def _ensure_previous(
    user: User, start: dt.date, previous: DailySnapshot | None
) -> DailySnapshot | None:
    """Supply the first day's real opening valuation without changing a finalized close."""
    if start == dt.date.min:
        return previous
    day = start - ONE_DAY
    if previous and previous.date == day:
        return previous
    base, created = _write_snapshot(user, day, previous)
    if created and previous is None:
        # The initial reference has no return of its own. A subsequent posting
        # on this day promotes it to a regular close through _write_snapshot.
        base.baseline_only = True
        base.save(update_fields=["baseline_only"])
    return base


def recalculate_days(
    user: User, days: list[dt.date], *, ensure_previous: bool = False, reprice_only: bool = False
) -> RecalculateResult:
    """Replay consecutive dates under the range lock, including gaps in storage."""
    previous = (
        DailySnapshot.objects.filter(user=user, date__lt=days[0], pending_close=False)
        .order_by("-date")
        .first()
    )
    result = RecalculateResult(recalculated=[], skipped=[], total=len(days))
    inputs = None
    for offset, day in enumerate(days):
        try:
            with transaction.atomic():
                if ensure_previous and offset == 0:
                    previous = _ensure_previous(user, day, previous)
                if offset == 0 and len(days) > 1:
                    inputs = RangeInputs.load(user, day, days[-1])
                previous, _ = _write_snapshot(
                    user, day, previous, reprice_only=reprice_only, inputs=inputs
                )
                if offset == len(days) - 1:
                    _refresh_successors(previous)
        except (DataError, ArithmeticError):
            # Roll back the failed day, including its dependencies. Later days
            # cannot use a freshly recalculated predecessor until this is fixed.
            result["skipped"].append({"date": day, "reason": "该日结算数据超出可计算或存储范围"})
            for later in days[offset + 1 :]:
                result["skipped"].append(
                    {"date": later, "reason": f"{day} 未能重算，缺少更新的基准"}
                )
            break
        result["recalculated"].append(day)
    return result
