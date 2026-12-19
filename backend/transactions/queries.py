"""Ledger reads for per-account posting dates, the transaction list, export and asset detail."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, NamedTuple
from uuid import UUID

from django.contrib.auth.models import User
from django.db import models
from django.db.models.functions import Least

from market_data.models import Asset
from transactions.domain.balances import replay_balances
from transactions.domain.ledger import CENT, ZERO, load_ledger
from transactions.domain.ledger_orders import prefetch_redemption_receipts
from transactions.models import RedemptionReceipt, Transaction, TransactionStatusChange


def first_posting_dates(through: date, *, user_id: int | None = None) -> dict[int, date]:
    """Earliest effective cash or settlement date per book, including historical SIP debits."""
    orders = Transaction.objects.filter(channel__user_id=models.F("user_id")).exclude(
        status=Transaction.Status.VOIDED
    )
    if user_id is not None:
        orders = orders.filter(user_id=user_id)
    # Mirror ledger.first_posting_date in one grouped query. A redemption reservation
    # changes no value, but a deferred order may already have a settled child receipt.
    posting = models.Case(
        models.When(
            type=Transaction.Type.SELL,
            venue=Transaction.Venue.OTC,
            then="receipts__confirm_date",
        ),
        models.When(
            type=Transaction.Type.BUY,
            venue=Transaction.Venue.OTC,
            status=Transaction.Status.CONFIRMED,
            then=Least("trade_date", "confirm_date"),
        ),
        models.When(
            models.Q(type=Transaction.Type.BUY) | models.Q(status=Transaction.Status.CONFIRMED),
            then="trade_date",
        ),
        output_field=models.DateField(),
    )
    starts = orders.values("user_id").annotate(first=models.Min(posting)).filter(first__lte=through)
    return dict(starts.values_list("user_id", "first"))


def _ordered_rows(user: User, **params: Any) -> models.QuerySet[Transaction]:
    """Share owner checks and stable ordering across the list and asset detail."""
    order = params.pop("ordering", "-trade_date")
    rows = Transaction.objects.filter(user=user, channel__user=user)
    if params.get("type") == "transfer":
        rows = rows.filter(type__in=[Transaction.Type.TRANSFER_IN, Transaction.Type.TRANSFER_OUT])
        del params["type"]
    dimensions = {
        "date_from": "trade_date__gte",
        "date_to": "trade_date__lte",
        "asset_code": "asset__code",
    }
    rows = rows.filter(**{dimensions.get(key, key): value for key, value in params.items()})
    field = models.F(order.removeprefix("-"))
    ordering = field.desc(nulls_last=True) if order.startswith("-") else field.asc(nulls_last=True)
    return rows.order_by(ordering, "-pk").select_related(
        "asset", "channel__preset", "remainder_cancellation"
    )


def recent_asset_transactions(user: User, asset: Asset) -> list[Transaction]:
    """The detail page needs settlement figures, but no reversal history."""
    rows = list(_ordered_rows(user, asset=asset)[:10])
    prefetch_redemption_receipts(rows)
    pending = [
        row for row in rows if row.type == "buy" and row.venue == "otc" and row.status == "pending"
    ]
    models.prefetch_related_objects(pending, "asset__rules")
    return rows


def transaction_rows(user: User, **params: Any) -> models.QuerySet[Transaction]:
    """Read the owner's filtered ledger with platform receipts and stable pagination order."""
    return _ordered_rows(user, **params).prefetch_related(
        "asset__rules",
        "receipts",
        models.Prefetch(
            "status_changes",
            queryset=TransactionStatusChange.objects.select_related("reconciliation").order_by(
                "-occurred_at", "-pk"
            )[:1],
            to_attr="latest_changes",
        ),
    )


def status_history(order: Transaction) -> models.QuerySet[TransactionStatusChange]:
    """Expose only replacements in the owner's ledger, ordered by actual operation."""
    return order.status_changes.annotate(
        visible_replacement=models.Case(
            models.When(replacement__user_id=order.user_id, then="replacement_id")
        )
    ).order_by("occurred_at", "pk")


def transfer_partner(order: Transaction) -> Transaction | None:
    """Find the other leg independently of pagination and list filters."""
    if not order.transfer_group:
        return None
    return Transaction.objects.exclude(pk=order.pk).get(
        user_id=order.user_id, transfer_group=order.transfer_group
    )


class RedemptionUnits(NamedTuple):
    """Settled, cancelled and still reserved units on a single application."""

    confirmed: Decimal
    cancelled: Decimal
    remaining: Decimal


@dataclass
class TransactionFigures:
    """Per-response projections, shared across rows and the two sides of a transfer."""

    transfers: dict[tuple[int, int], dict[UUID, Decimal]] = field(default_factory=dict)
    redemptions: dict[int, RedemptionUnits] = field(default_factory=dict)

    def transfer_cost(self, order: Transaction) -> Decimal | None:
        """Replay unrounded costs once per book and asset, using the full current history."""
        if not order.transfer_group or order.status != Transaction.Status.CONFIRMED:
            return None
        key = (order.user_id, order.asset_id)
        if key not in self.transfers:
            amounts: dict[UUID, Decimal] = {}
            replay_balances(
                load_ledger(order.user, date.max, asset=order.asset), transfer_amounts=amounts
            )
            self.transfers[key] = amounts
        return self.transfers[key][order.transfer_group].quantize(CENT)

    def redemption_units(self, order: Transaction) -> RedemptionUnits | None:
        """Handle both a cancellation on the last fill and a later independent release."""
        if order.type != Transaction.Type.SELL or order.venue != Transaction.Venue.OTC:
            return None
        if order.pk not in self.redemptions:
            fills = list(order.receipts.all())
            confirmed = sum((fill.shares for fill in fills), ZERO)
            cancelled = ZERO
            cancellation = getattr(order, "remainder_cancellation", None)
            if cancellation:
                cancelled = cancellation.released_shares
            elif any(fill.remainder == RedemptionReceipt.Remainder.CANCEL for fill in fills):
                cancelled = (order.shares or ZERO) - confirmed
            remaining = ZERO
            if order.status == Transaction.Status.PENDING:
                remaining = (order.shares or ZERO) - confirmed - cancelled
            self.redemptions[order.pk] = RedemptionUnits(confirmed, cancelled, remaining)
        return self.redemptions[order.pk]
