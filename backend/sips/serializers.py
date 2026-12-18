"""SIP plan filters, terms and payment projections."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from rest_framework import serializers

from core.api import AssetChannelFilterSerializer
from core.fields import ISODateField
from sips.domain.cycle import Period
from sips.models import SIPCreateRequest, SIPPlan, SIPReconciliation
from sips.queries import PlanRow


class SIPPlanFilterSerializer(AssetChannelFilterSerializer):
    """定位参数由定投分页器校验，不传给计划筛选查询。"""

    pagination_params = AssetChannelFilterSerializer.pagination_params | {"locate"}


class SIPTermsSerializer(serializers.Serializer[SIPPlan]):
    """Validate editable terms against the plan version locked by the caller."""

    amount = serializers.DecimalField(14, 2, min_value=Decimal("0.01"))
    frequency = serializers.ChoiceField(choices=SIPPlan.Frequency.choices)
    deduction_day = serializers.IntegerField(required=False, allow_null=True)
    on_non_trading = serializers.ChoiceField(
        choices=SIPPlan.OnNonTrading.choices, default=SIPPlan.OnNonTrading.POSTPONE
    )
    end_type = serializers.ChoiceField(choices=SIPPlan.EndType.choices)
    end_count = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=2**31 - 1
    )
    end_date = ISODateField(required=False, allow_null=True)

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        """Reject unexpected writes and discard both inapplicable daily inputs before parsing."""
        if isinstance(data, Mapping):
            if unknown := data.keys() - self.fields.keys():
                raise serializers.ValidationError(dict.fromkeys(unknown, "不允许写入此字段"))
            if not data:
                raise serializers.ValidationError("请提交计划字段")
            if data.get("frequency", getattr(self.instance, "frequency", None)) == "daily":
                data = {key: data[key] for key in data}
                data.update(deduction_day=None, on_non_trading="postpone")
        return super().to_internal_value(data)


class SIPCreateSerializer(SIPTermsSerializer):
    """Creation also binds the asset, owner channel and original cycle anchor."""

    asset_code = serializers.CharField(max_length=8)
    channel_id = serializers.IntegerField(min_value=1)
    start_date = ISODateField()

    def validate_start_date(self, value: date) -> date:
        """Accept historical starts from the ledger's supported lower bound."""
        if value < date(2000, 1, 1):
            raise serializers.ValidationError("起始日不能早于 2000-01-01")
        return value


class SIPCreateRequestSerializer(serializers.ModelSerializer[SIPCreateRequest]):
    """新建请求的原始条款及服务端核定的处理结果。"""

    status = serializers.ChoiceField(choices=SIPCreateRequest.Status.choices, read_only=True)
    terms = SIPCreateSerializer(read_only=True)
    plan_id = serializers.IntegerField(read_only=True, allow_null=True)

    class Meta:
        """不接受客户端指定状态、账号或计划关联。"""

        model = SIPCreateRequest
        fields = (
            "id",
            "status",
            "terms",
            "asset_name",
            "currency",
            "channel_name",
            "created_at",
            "expires_at",
            "plan_id",
        )
        read_only_fields = fields


class SIPConfirmSerializer(serializers.Serializer[dict[str, Any]]):
    """确认时只允许指定服务端签发的请求编号，条款不能再改写。"""

    request_id = serializers.UUIDField()

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """拒绝将修改过的条款混在确认请求中。"""
        if self.initial_data.keys() != {"request_id"}:
            raise serializers.ValidationError("确认新建只需提交请求编号")
        return attrs


class SIPUpdateSerializer(SIPTermsSerializer):
    """Submit either a status action alone or a partial edit to future terms."""

    status = serializers.ChoiceField(
        choices=SIPPlan.Status.choices, required=False, help_text="变更状态时仅提交 status。"
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Keep a status action separate from changes to the terms."""
        if "status" in attrs:
            if self.initial_data.keys() != {"status"}:
                raise serializers.ValidationError("请单独提交计划状态修改")
            return {"status": attrs["status"]}
        return super().validate(attrs)


class SIPPostponementSerializer(serializers.Serializer[Period]):
    """本期顺延的原定日和执行日，两者均独立于下一次扣款预告。"""

    scheduled = serializers.DateField()
    execution = serializers.DateField()


class SIPPlanSerializer(serializers.Serializer[PlanRow]):
    """定投列表，资产币种下的金额统一返回字符串。"""

    id = serializers.IntegerField(source="plan.pk")
    version = serializers.DateTimeField(source="plan.updated_at")
    asset_code = serializers.CharField(source="plan.asset.code")
    asset_name = serializers.CharField(source="plan.asset.name")
    currency = serializers.CharField(source="plan.asset.currency")
    channel_id = serializers.IntegerField(source="plan.channel_id")
    channel_name = serializers.CharField(source="plan.channel.display_name")
    amount = serializers.DecimalField(source="plan.amount", max_digits=14, decimal_places=2)
    frequency = serializers.ChoiceField(source="plan.frequency", choices=SIPPlan.Frequency.choices)
    deduction_day = serializers.IntegerField(source="plan.deduction_day", allow_null=True)
    on_non_trading = serializers.ChoiceField(
        source="plan.on_non_trading", choices=SIPPlan.OnNonTrading.choices
    )
    start_date = serializers.DateField(source="plan.start_date")
    end_type = serializers.ChoiceField(source="plan.end_type", choices=SIPPlan.EndType.choices)
    end_count = serializers.IntegerField(source="plan.end_count", allow_null=True)
    end_date = serializers.DateField(source="plan.end_date", allow_null=True)
    status = serializers.ChoiceField(source="plan.status", choices=SIPPlan.Status.choices)
    next_deduction_date = serializers.DateField(allow_null=True)
    next_scheduled_date = serializers.DateField(source="next_period.scheduled", allow_null=True)
    current_postponement = SIPPostponementSerializer(allow_null=True)
    total_invested = serializers.DecimalField(
        source="history.total_invested", max_digits=None, decimal_places=2
    )
    due_unconfirmed = serializers.IntegerField(source="history.due_unconfirmed")
    confirmed_count = serializers.IntegerField(source="history.confirmed_count", required=False)
    pending_count = serializers.IntegerField(source="history.pending_count", required=False)
    last_skip_reason = serializers.CharField(source="last_skip.skip_reason", allow_null=True)
    last_skip_scheduled_date = serializers.DateField(source="last_skip.scheduled", allow_null=True)
    show_last_skip = serializers.BooleanField(help_text="最近一次休市与本期相关，可在卡片标注。")

    def to_representation(self, instance: PlanRow) -> dict[str, Any]:
        """按次数计划额外公开已完成和预占的名额。"""
        row = super().to_representation(instance)
        if instance.plan.end_type != SIPPlan.EndType.BY_COUNT:
            del row["confirmed_count"], row["pending_count"]
        return row


class ReconciliationRow(serializers.ModelSerializer[SIPReconciliation]):
    """Platform statement decision accessible from either ledger row."""

    original_id = serializers.IntegerField(source="change.transaction_id")
    replacement_id = serializers.IntegerField(source="reviewed_replacement_id")
    decision = serializers.CharField(source="get_decision_display")

    class Meta:
        """Use the dated decision even when neither row changed."""

        model = SIPReconciliation
        fields = ["occurred_at", "original_id", "replacement_id", "decision"]
