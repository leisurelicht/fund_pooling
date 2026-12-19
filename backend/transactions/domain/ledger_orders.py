"""用于单日和区间重放的账本读取。"""

from datetime import date

from django.contrib.auth.models import User
from django.db.models import Q

from market_data.models import Asset
from transactions.models import Transaction


def load_orders(user: User, day: date, *, asset: Asset | None = None) -> list[Transaction]:
    """预取截至末日可能影响账本的流水、成交回执和撤余记录。"""
    orders = (
        Transaction.objects.filter(
            Q(trade_date__lte=day)
            | Q(type="buy", venue="otc", status="confirmed", confirm_date__lte=day)
            | Q(type="sell", venue="otc", effective_application_date__lte=day),
            user=user,
            channel__user=user,
        )
        .exclude(status=Transaction.Status.VOIDED)
        .select_related("asset", "channel__preset", "remainder_cancellation")
        .prefetch_related("receipts")
        .order_by("created_at", "pk")
    )
    if asset is not None:
        orders = orders.filter(asset=asset)
    return list(orders)
