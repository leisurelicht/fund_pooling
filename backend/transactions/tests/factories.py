"""Construct complete ledger facts for accounting tests that bypass the write API."""

from decimal import Decimal
from http import HTTPStatus
from typing import Any
from uuid import uuid4

from django.db import transaction
from django.test import Client
from django.urls import reverse

from transactions.models import RedemptionReceipt, Transaction


@transaction.atomic
def create_entry(**fields: Any) -> Transaction:
    """Post a single execution on the trade day unless the fixture specifies another date."""
    if fields.get("status") != "confirmed" or fields["type"] not in {"buy", "sell"}:
        return Transaction.objects.create(**fields)
    otc = fields["venue"] == "otc"
    if otc:
        fields.setdefault("confirm_date", fields["trade_date"])
    if fields["type"] == "buy":
        if otc:
            fields.setdefault("confirmed_amount", fields["amount"])
        return Transaction.objects.create(**fields)

    gross = Decimal(fields["amount"])
    if "net_proceeds" not in fields:
        fields.setdefault("fee", 0)
        fields["net_proceeds"] = gross - Decimal(fields["fee"])
    fields.setdefault("nav", (gross / Decimal(fields["shares"])).quantize(Decimal("0.0001")))
    sale = Transaction.objects.create(**fields)
    if otc:
        assert sale.confirm_date is not None and sale.nav is not None and sale.shares is not None
        assert sale.amount is not None and sale.net_proceeds is not None
        RedemptionReceipt.objects.create(
            transaction=sale,
            client_request_id=uuid4(),
            result_version=sale.updated_at,
            confirm_date=sale.confirm_date,
            shares=sale.shares,
            nav=sale.nav,
            amount=sale.amount,
            fee=sale.fee,
            net_proceeds=sale.net_proceeds,
            fx_rate=sale.fx_rate,
            remainder=RedemptionReceipt.Remainder.COMPLETE,
        )
    return sale


def post_receipt(client: Client, order: Transaction, **outcome: Any) -> None:
    """Post a fill or a cancellation with the current version and verify it committed."""
    data = dict(client_request_id=str(uuid4()), version=order.updated_at.isoformat()) | outcome
    response = client.post(
        reverse("transactions:confirm", args=[order.pk]), data, content_type="application/json"
    )
    assert response.status_code == HTTPStatus.OK, response.content
    order.refresh_from_db()
