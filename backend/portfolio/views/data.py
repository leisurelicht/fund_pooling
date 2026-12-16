"""清空前的只读预览与当前用户的账本删除。"""

from collections import Counter
from collections.abc import Mapping
from typing import Any

from django.db import DatabaseError, models, transaction
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import permissions, serializers, status
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from channels.models import UserChannel
from core.api import current_user
from portfolio.models import QuoteSyncState
from sips.models import (
    SIPMissingRate,
    SIPPlan,
    SIPReconciliation,
    SIPScheduleWindow,
    SIPSlotOccupancy,
)
from snapshots.models import DailySnapshot, SnapshotFxDependency, SnapshotPriceDependency
from snapshots.settlement import lock_snapshot_book
from transactions.models import (
    RedemptionCancellation,
    RedemptionReceipt,
    Transaction,
    TransactionStatusChange,
)

# 删除顺序与外键相反，先释放渠道和计划上的引用。关联表由 Django 级联删除，
# 例如已占用的期次随交易删除，空期次随计划删除。两次的实际行数都计入回执。
_SCOPE: dict[str, tuple[type[models.Model], str]] = {
    "transactions": (Transaction, "user"),
    "sip_plans": (SIPPlan, "user"),
    "channels": (UserChannel, "user"),
    "snapshots": (DailySnapshot, "user"),
    "sync_states": (QuoteSyncState, "user"),
    "redemption_receipts": (RedemptionReceipt, "transaction__user"),
    "redemption_cancellations": (RedemptionCancellation, "transaction__user"),
    "transaction_status_changes": (TransactionStatusChange, "transaction__user"),
    "sip_reconciliations": (SIPReconciliation, "change__transaction__user"),
    "sip_slot_occupancies": (SIPSlotOccupancy, "plan__user"),
    "sip_schedule_windows": (SIPScheduleWindow, "plan__user"),
    "sip_missing_rates": (SIPMissingRate, "plan__user"),
    "snapshot_price_dependencies": (SnapshotPriceDependency, "snapshot__user"),
    "snapshot_fx_dependencies": (SnapshotFxDependency, "snapshot__user"),
}
_COUNTS = inline_serializer(
    name="PortfolioDataCounts",
    fields={key: serializers.IntegerField(min_value=0) for key in ("user_id", *_SCOPE)},
)


class DataClearSerializer(serializers.Serializer[dict[str, Any]]):
    """确认文字不裁剪空白。用户编号只检查预览后是否切换了账号。"""

    confirm_text = serializers.CharField(trim_whitespace=False)
    user_id = serializers.IntegerField(required=False)

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        """拒绝额外字段，不能将清空目标指定为其他用户。"""
        if isinstance(data, Mapping):
            if unknown := data.keys() - self.fields.keys():
                raise serializers.ValidationError(dict.fromkeys(unknown, "不允许写入此字段"))
            if "user_id" in data and (
                type(data["user_id"]) is not int or data["user_id"] != self.context["user"].pk
            ):
                raise serializers.ValidationError({"user_id": "账号已切换，请重新核对账本"})
        return super().to_internal_value(data)

    def validate_confirm_text(self, value: str) -> str:
        """仅在口令逐字相符时删除。"""
        if value != "确认删除":
            raise serializers.ValidationError("请输入「确认删除」")
        return value


class DataStatsView(APIView):
    """按清空范围返回当前账本的行数，不为首次访问新建任何记录。"""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(responses=_COUNTS)
    @transaction.atomic
    def get(self, request: Request) -> Response:
        """读取同一时点的账本数据，提交时由删除操作重新计数。"""
        user = current_user(request)
        lock_snapshot_book(user)
        counts = {
            key: model._default_manager.filter(**{owner: user}).count()
            for key, (model, owner) in _SCOPE.items()
        }
        return Response({"user_id": user.pk, **counts}, headers={"Cache-Control": "no-store"})


class DataClearView(APIView):
    """清空当前登录用户的个人账本，保留账号、个人偏好、资产字典及所有共享行情。"""

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [JSONParser]

    @extend_schema(request=DataClearSerializer, responses=_COUNTS)
    def post(self, request: Request) -> Response:
        """写入与清空共用账本锁，在全部删除提交后返回主表和关联表实际删除数。"""
        user = current_user(request)
        form = DataClearSerializer(data=request.data, context={"user": user})
        form.is_valid(raise_exception=True)
        deleted: Counter[str] = Counter()
        try:
            with transaction.atomic():
                lock_snapshot_book(user)
                for model, owner in _SCOPE.values():
                    if owner != "user":
                        continue
                    _, counts = model._default_manager.filter(user=user).delete()
                    deleted.update(counts)
        except DatabaseError:
            return Response(
                {"detail": "账本清空失败，请重新核对账本后重试"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        result = {key: deleted[model._meta.label] for key, (model, _) in _SCOPE.items()}
        return Response({"user_id": user.pk, **result})
