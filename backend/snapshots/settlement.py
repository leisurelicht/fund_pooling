"""每日结算与自动、手动重算，共用同一套锁与写入逻辑。"""

import datetime as dt
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from typing import TypedDict

from django.contrib.auth.models import User
from django.db import DataError, connection, transaction
from django.utils import timezone

from market_data.calendar import ONE_DAY
from market_data.services.quotes import lock_market_data
from portfolio.domain.market_history import MarketHistory, load_market_history
from portfolio.domain.position import group_by_asset, value_ledger, value_positions
from portfolio.domain.valuation import settlement_cutoff
from snapshots.batch import SnapshotBatch
from snapshots.locks import lock_snapshot_book
from snapshots.models import DailySnapshot, DependencyScope
from snapshots.quote_uses import index_positions
from snapshots.repairs import dependent_returns, refresh_affected
from snapshots.returns import freeze_inputs, refresh_return, save_gaps
from transactions.domain.balances import Balances, advance_balances
from transactions.domain.ledger import CENT, Ledger, load_ledger, replay_interval
from transactions.domain.ledger_orders import load_orders


@dataclass
class RangeInputs:
    """Forward-only accounting state scoped to a single locked replay."""

    ledgers: Iterator[Ledger]
    history: MarketHistory
    batch: SnapshotBatch
    balances: Balances = field(default_factory=dict)

    @classmethod
    def load(
        cls, user: User, days: list[dt.date], previous: DailySnapshot | None = None
    ) -> "RangeInputs":
        """Read all required rows under the same repeatable-read snapshot."""
        orders = load_orders(user, days[-1])
        assets = {order.asset_id: order.asset for order in orders}
        return cls(
            replay_interval(orders, days),
            load_market_history(assets, days[0], days[-1]),
            SnapshotBatch(user, days, previous),
        )

    def advance(self, day: dt.date) -> Ledger:
        """Carry channel costs across closes without feeding rounded totals back into the book."""
        ledger = next(self.ledgers)
        if ledger.day != day:
            raise ValueError("重放日期与待结算日期不一致")
        advance_balances(self.balances, ledger)
        return ledger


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
    if inputs is None:
        ledger = load_ledger(user, day)
        rows, totals = value_ledger(ledger, group="asset", as_of=cutoff)
    else:
        ledger = inputs.advance(day)
        rows, totals = value_positions(
            ledger,
            group_by_asset(list(inputs.balances.values())),
            as_of=cutoff,
            history=inputs.history,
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
    if inputs is not None:
        snapshot = DailySnapshot(user=user, date=day, **valuation)
        created = inputs.batch.add(
            snapshot,
            freeze_inputs(user, ledger, totals, previous),
            rows,
            totals.valuation_gaps,
            reprice_only=reprice_only,
        )
        return snapshot, created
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
    if len(days) > 1:
        try:
            with transaction.atomic():
                base = _ensure_previous(user, days[0], previous) if ensure_previous else previous
                inputs = RangeInputs.load(user, days, base)
                for day in days:
                    _write_snapshot(
                        user, day, inputs.batch.previous, reprice_only=reprice_only, inputs=inputs
                    )
                inputs.batch.flush()
                assert inputs.batch.previous is not None
                _refresh_successors(inputs.batch.previous)
            result["recalculated"] = days.copy()
            return result
        except (DataError, ArithmeticError):
            # PostgreSQL reports an overflow for the statement, not the date.
            # Discard the staged state and locate the first invalid close below.
            pass

    for offset, day in enumerate(days):
        try:
            with transaction.atomic():
                if ensure_previous and offset == 0:
                    previous = _ensure_previous(user, day, previous)
                previous, _ = _write_snapshot(user, day, previous, reprice_only=reprice_only)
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
