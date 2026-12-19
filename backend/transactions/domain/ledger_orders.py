"""用于单日和区间重放的账本读取。"""

from datetime import date

from django.contrib.auth.models import User
from django.db.models import Prefetch, Q, prefetch_related_objects

from channels.models import UserChannel
from market_data.models import Asset
from transactions.models import Transaction


def prefetch_redemption_receipts(orders: list[Transaction]) -> None:
    """只有场外赎回可能有子回执，避免为其他每笔流水创建空的关联查询集。"""
    redemptions = [tx for tx in orders if tx.type == "sell" and tx.venue == "otc"]
    prefetch_related_objects(redemptions, "receipts")


def load_orders(
    user: User, day: date, *, asset: Asset | None = None, share_relations: bool = False
) -> list[Transaction]:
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
        .select_related("remainder_cancellation")
        .order_by("created_at", "pk")
    )
    if asset is not None:
        orders = orders.filter(asset=asset)
    if share_relations:
        # 同一只读事务内，每个渠道和资产只构造一次。详情已读取了目标资产。
        channels = UserChannel.objects.select_related("preset").order_by()
        orders = orders.prefetch_related(Prefetch("channel", queryset=channels))
        if asset is None:
            orders = orders.prefetch_related("asset")
    else:
        # 日结和写入校验保持联表读取，减少持锁期间的数据库往返。
        orders = orders.select_related("asset", "channel__preset")
    rows = list(orders)
    if share_relations and asset is not None:
        for row in rows:
            row.asset = asset
    prefetch_redemption_receipts(rows)
    return rows
