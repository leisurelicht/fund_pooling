"""Shared ledger fixture for confirmation, correction and scheduled deductions."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset
from transactions.domain.ledger import load_ledger
from transactions.models import Transaction
from transactions.tests.factories import create_entry


class ConfirmationBook:
    """A private holding with 100 units and 1,000 CNY of opening cost."""

    mon = date(2026, 11, 16)
    tue = mon + timedelta(days=1)
    wed = mon + timedelta(days=2)
    thu = mon + timedelta(days=3)
    fri = mon + timedelta(days=4)
    user: User
    asset: Asset
    bank: UserChannel
    client: Client

    def seed(self) -> None:
        """Create dates and ownership through the normal model contracts."""
        self.user = User.objects.create_user("otc", email="otc@example.invalid")
        self.asset = Asset.objects.create(code="OTC", type="index", name="基金")
        self.bank = UserChannel.objects.create(user=self.user, name="本账本")
        open_page(self.client, self.user)
        self.order("opening_balance", amount=1000, shares=100, status="confirmed")

    def order(self, kind: str, **fields: Any) -> Transaction:
        """Enter the original application without pre-registering a result."""
        return create_entry(
            **(
                dict(
                    user=self.user,
                    asset=self.asset,
                    channel=self.bank,
                    type=kind,
                    venue="otc",
                    trade_date=self.mon,
                )
                | fields
            )
        )

    def url(self, order: Transaction) -> str:
        """Confirmation accepts one original application id."""
        return reverse("transactions:confirm", args=[order.pk])

    def post(self, order: Transaction, **data: Any) -> Any:
        """Submit a platform result through the authenticated router."""
        return self.client.post(self.url(order), data, content_type="application/json")

    def partial(self, order: Transaction, **overrides: Any) -> dict[str, Any]:
        """Fifty of eighty shares are filled on Wednesday."""
        return (
            dict(
                shares="50",
                nav="8.0001",
                fee="5",
                net_proceeds="395.00",
                confirm_date=str(self.wed),
                remainder_action="defer",
                client_request_id=str(uuid4()),
                version=order.updated_at.isoformat(),
            )
            | overrides
        )

    def holdings(self, day: date) -> tuple[Decimal, Decimal, Decimal]:
        """Inspect actual holdings, free units, and that day's cash flow."""
        ledger = load_ledger(self.user, day)
        held = sum((s.share_change for s in ledger.settlements), Decimal(0))
        free = held - ledger.reserved_shares[self.asset.pk, self.bank.pk, "otc"]
        return held, free, ledger.net_inflow
