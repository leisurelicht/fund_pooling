"""Preserve verifiable 0004 daily cash adjustments before subsequent ledger edits."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.db import migrations, models
from django.db.models import Prefetch

CENT = Decimal("0.01")
ZERO = Decimal(0)


@dataclass
class Pool:
    shares: Decimal = ZERO
    cost: Decimal = ZERO
    realized: Decimal = ZERO


@dataclass
class Fill:
    day: date
    order: models.Model
    booked: datetime
    shares: Decimal
    amount: Decimal


def transfers(events):
    groups = defaultdict(list)
    for e in events:
        if e.order.transfer_group:
            groups[e.order.transfer_group].append(e)
    paired = {}
    for legs in groups.values():
        if len(legs) != 2:
            continue
        src, dst = sorted(legs, key=lambda e: e.shares)
        if (
            src.order.type == "transfer_out"
            and dst.order.type == "transfer_in"
            and src.order.asset_id == dst.order.asset_id
            and src.day == dst.day
            and -src.shares == dst.shares > 0
        ):
            paired[src.order.pk] = dst.order
    return paired


def grouped_cost_pools(events):
    """Replay frozen 0004 weighted cost in each channel, then combine for snapshot rounding."""
    buckets = defaultdict(Pool)
    paired = transfers(events)
    incoming = {o.pk for o in paired.values()}

    def pool(order):
        return buckets[order.asset_id, order.venue, order.asset.currency, order.channel_id]

    for e in sorted(events, key=lambda e: (e.day, e.booked, e.order.pk)):
        order = e.order
        if order.pk in incoming:
            continue
        src = pool(order)
        if order.type in ("buy", "opening_balance", "transfer_in"):
            src.shares += e.shares
            src.cost += e.amount
            if order.type == "opening_balance":
                src.realized += order.realized_gain or ZERO
        elif order.type in ("sell", "transfer_out"):
            units = abs(e.shares)
            removed_cost = src.cost * (units / src.shares) if src.shares > 0 else ZERO
            src.shares -= units
            src.cost -= removed_cost
            if order.type == "sell":
                src.realized += e.amount - removed_cost
            else:
                src.realized -= (order.fee or ZERO) * order.fx_rate
                if order.pk in paired:
                    dest = pool(paired[order.pk])
                    dest.shares += units
                    dest.cost += removed_cost
        elif order.type == "cash_dividend":
            src.realized += e.amount
        elif order.type in ("share_adjustment", "reinvest_dividend"):
            src.shares += e.shares
    combined = defaultdict(Pool)
    for (asset, venue, currency, _), bucket in buckets.items():
        total = combined[asset, "nav" if venue == "otc" else "close", currency]
        total.shares += bucket.shares
        total.cost += bucket.cost
        total.realized += bucket.realized
    return combined


class HistoricalBook:
    """Read 0004 models at one original observation time, including later-dated settlements."""

    def __init__(self, apps, db, snap):
        self.snap = snap
        self.prices = apps.get_model("portfolio", "AssetPrice").objects.using(db)
        self.rates = apps.get_model("portfolio", "FxRate").objects.using(db)
        self.cash = defaultdict(Decimal)
        self.events = []
        self.transit = ZERO

    def record(self, order):
        day = self.snap.date
        effective = (order.confirm_date if order.venue == "otc" else None) or order.trade_date
        if order.type == "buy":
            paid = order.amount * order.fx_rate
            self.cash[order.trade_date] += paid
            if order.status == "failed" and order.failed_on and order.failed_on <= day:
                self.cash[order.failed_on] -= paid
            elif order.status == "confirmed" and effective <= day:
                original = (
                    order.confirmed_amount if order.confirmed_amount is not None else order.amount
                )
                cost = original * order.fx_rate
                self.cash[effective] -= paid - cost
                self.events.append(
                    Fill(effective, order, order.created_at, order.shares or ZERO, cost)
                )
            else:
                self.transit += paid
        elif order.type == "sell" and order.status != "failed":
            receipts = [r for r in order.original_receipts if r.created_at <= self.snap.created_at]
            fills = [(r.confirm_date, r) for r in receipts]
            if not receipts and order.status == "confirmed":
                fills.append((effective, order))
            for d, fill in fills:
                if d > day:
                    continue
                net = fill.net_proceeds
                if net is None:
                    net = fill.amount - (fill.fee or ZERO)
                proceeds = net * fill.fx_rate
                self.cash[d] -= proceeds
                self.events.append(Fill(d, order, fill.created_at, fill.shares or ZERO, proceeds))
        elif order.type != "sell" and order.status == "confirmed":
            self.events.append(
                Fill(
                    order.trade_date,
                    order,
                    order.created_at,
                    order.shares,
                    order.amount * order.fx_rate,
                )
            )

    def value(self, asset, kind, currency, day, shares):
        price = (
            self.prices.filter(
                asset_id=asset, kind=kind, date__lte=day, created_at__lte=self.snap.created_at
            )
            .order_by("-date")
            .values_list("price", flat=True)
            .first()
        )
        rate = (
            Decimal(1)
            if currency == "CNY"
            else self.rates.filter(
                base=currency, quote="CNY", date__lte=day, created_at__lte=self.snap.created_at
            )
            .order_by("-date")
            .values_list("rate", flat=True)
            .first()
        )
        if price is not None and rate is not None:
            return shares * price * rate
        return None

    def reconciles(self):
        """Numeric old returns require complete valuations at both ends, including liquidated gains."""
        market = cost = gain = realized = ZERO
        for (asset, kind, currency), pool in grouped_cost_pools(self.events).items():
            realized += pool.realized.quantize(CENT)
            if pool.shares > 0:
                value = self.value(asset, kind, currency, self.snap.date, pool.shares)
                if value is None:
                    return False
                market += value.quantize(CENT)
                cost += pool.cost.quantize(CENT)
                gain += (value - pool.cost).quantize(CENT)
        snap = self.snap
        return (
            not snap.missing_price
            and not snap.missing_fx
            and (
                market,
                cost,
                gain,
                realized,
                self.transit.quantize(CENT),
                self.cash[snap.date].quantize(CENT),
            )
            == (
                snap.total_market_value,
                snap.remaining_cost,
                snap.holding_gain,
                snap.realized_gain,
                snap.in_transit,
                snap.net_inflow,
            )
        )

    def daily_adjustments(self, previous):
        snap = self.snap
        self.cash[snap.date] = snap.net_inflow  # the original last day's cash was rounded first
        terms = defaultdict(
            Decimal, {d: -cash for d, cash in self.cash.items() if d > previous.date}
        )
        openings = defaultdict(Decimal)
        for e in self.events:
            if e.day <= previous.date:
                continue
            order = e.order
            if order.type == "cash_dividend":
                terms[e.day] += e.amount
            elif order.type in ("transfer_in", "transfer_out"):
                return None
            elif order.type == "opening_balance" and e.shares:
                kind = "nav" if order.venue == "otc" else "close"
                openings[e.day, order.asset_id, kind, order.asset.currency] += e.shares
        for (day, asset, kind, currency), shares in openings.items():
            amount = self.value(asset, kind, currency, day, shares)
            if amount is None:
                return None
            terms[day] -= amount.quantize(CENT)
        change = (
            snap.total_market_value
            + snap.in_transit
            - previous.total_market_value
            - previous.in_transit
        )
        if (change + sum(terms.values(), ZERO)).quantize(CENT) != snap.daily_gain:
            return None
        return {str(d): str(v) for d, v in terms.items() if v}


def original_book(apps, db, snap, orders):
    book = HistoricalBook(apps, db, snap)
    for order in orders:
        if order.created_at > snap.created_at:
            continue
        if order.updated_at > snap.created_at:
            return None  # its original trade date could be anywhere in the interval
        if order.status != "voided" and order.trade_date <= snap.date:
            book.record(order)
    return book if book.reconciles() else None


def freeze_legacy_returns(apps, schema_editor):
    Snapshot = apps.get_model("portfolio", "DailySnapshot")
    Order = apps.get_model("portfolio", "Transaction")
    Receipt = apps.get_model("portfolio", "RedemptionReceipt")
    db = schema_editor.connection.alias
    snapshots = Snapshot.objects.using(db)
    previous = None
    checked_pk, checked_ok = None, False
    updates = []
    for snap in snapshots.order_by("user_id", "date").iterator(chunk_size=512):
        if previous is None or previous.user_id != snap.user_id:
            previous = None
            orders = list(
                Order.objects.using(db)
                .filter(user_id=snap.user_id)
                .select_related("asset")
                .prefetch_related(
                    Prefetch(
                        "receipts", queryset=Receipt.objects.using(db), to_attr="original_receipts"
                    )
                )
            )
        original = previous
        if original and original.created_at > snap.created_at:
            # A backdated snapshot inserted later was not the base at original settlement.
            original = (
                snapshots.filter(
                    user_id=snap.user_id, date__lt=snap.date, created_at__lte=snap.created_at
                )
                .order_by("-date")
                .first()
            )
        if original is not None and snap.daily_gain is not None:
            base = original.total_market_value + original.in_transit
            adjustment = snap.daily_gain - snap.total_market_value - snap.in_transit + base
            baseline_ok = (
                checked_ok
                if original.pk == checked_pk
                else original_book(apps, db, original, orders) is not None
            )
            closing = original_book(apps, db, snap, orders)
            daily = closing.daily_adjustments(original) if closing and baseline_ok else None
            checked_pk, checked_ok = snap.pk, closing is not None
            snap.return_inputs = {
                "legacy": {
                    "previous_date": str(original.date),
                    "adjustment": str(adjustment),
                    "daily_adjustments": daily,
                }
            }
            updates.append(snap)
        if len(updates) >= 512:
            snapshots.bulk_update(updates, ["return_inputs"])
            updates.clear()
        previous = snap
    if updates:
        snapshots.bulk_update(updates, ["return_inputs"])


class Migration(migrations.Migration):
    dependencies = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
    operations = [
        migrations.AlterField(
            model_name="dailysnapshot",
            name="daily_gain_pct",
            field=models.DecimalField(blank=True, decimal_places=4, max_digits=20, null=True),
        ),
        migrations.AddField(
            model_name="dailysnapshot",
            name="return_inputs",
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="dailysnapshot",
            name="valuation_inputs",
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
        migrations.RunPython(freeze_legacy_returns, migrations.RunPython.noop),
    ]
