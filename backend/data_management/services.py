"""个人账本的统计和清理共用范围，保留账号、偏好和共享行情。"""

from collections import Counter

from django.contrib.auth.models import User
from django.db import models, transaction

from channels.models import UserChannel
from quote_sync.models import QuoteSyncState
from sips.models import (
    SIPCreateRequest,
    SIPMissingRate,
    SIPPlan,
    SIPReconciliation,
    SIPScheduleWindow,
    SIPSlotOccupancy,
)
from snapshots.locks import lock_snapshot_book
from snapshots.models import (
    DailySnapshot,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    SnapshotQuoteUse,
    SnapshotRebuild,
)
from transactions.models import (
    RedemptionCancellation,
    RedemptionReceipt,
    Transaction,
    TransactionStatusChange,
)

# 删除顺序与外键相反，先释放渠道和计划上的引用。关联表由 Django 级联删除，
# 例如已占用的期次随交易删除，空期次随计划删除。两次的实际行数都计入回执。
SCOPE: dict[str, tuple[models.Manager[models.Model], str]] = {
    "transactions": (Transaction.objects, "user"),
    "sip_create_requests": (SIPCreateRequest.objects, "user"),
    "sip_plans": (SIPPlan.objects, "user"),
    "channels": (UserChannel.objects, "user"),
    "snapshot_rebuilds": (SnapshotRebuild.objects, "user"),
    "snapshots": (DailySnapshot.objects, "user"),
    "sync_states": (QuoteSyncState.objects, "user"),
    "redemption_receipts": (RedemptionReceipt.objects, "transaction__user"),
    "redemption_cancellations": (RedemptionCancellation.objects, "transaction__user"),
    "transaction_status_changes": (TransactionStatusChange.objects, "transaction__user"),
    "sip_reconciliations": (SIPReconciliation.objects, "change__transaction__user"),
    "sip_slot_occupancies": (SIPSlotOccupancy.objects, "plan__user"),
    "sip_schedule_windows": (SIPScheduleWindow.objects, "plan__user"),
    "sip_missing_rates": (SIPMissingRate.objects, "plan__user"),
    "snapshot_price_dependencies": (SnapshotPriceDependency.objects, "snapshot__user"),
    "snapshot_fx_dependencies": (SnapshotFxDependency.objects, "snapshot__user"),
    "snapshot_quote_uses": (SnapshotQuoteUse.objects, "snapshot__user"),
}


@transaction.atomic
def data_stats(user: User) -> dict[str, int]:
    """持锁读取各表，避免清空预览混合不同时间点的记录数。"""
    lock_snapshot_book(user)
    counts = {
        key: manager.filter(**{owner: user}).count() for key, (manager, owner) in SCOPE.items()
    }
    return {"user_id": user.pk, **counts}


@transaction.atomic
def clear_data(user: User) -> dict[str, int]:
    """按外键顺序删除当前账本，按数据库实际删除的行数统计级联结果。"""
    lock_snapshot_book(user)
    deleted: Counter[str] = Counter()
    for manager, owner in SCOPE.values():
        if owner == "user":
            _, counts = manager.filter(user=user).delete()
            deleted.update(counts)
    result = {key: deleted[manager.model._meta.label] for key, (manager, _) in SCOPE.items()}
    return {"user_id": user.pk, **result}
