"""SIP plan filters, terms and payment projections."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from rest_framework import serializers

from portfolio.domain.sips import DAYS_PER_WEEK, LAST_MONTHLY_DAY, Period, PlanRow
from portfolio.models import SIPPlan

from .common import AssetChannelFilterSerializer, SnapshotRangeDateField


class SIPPlanFilterSerializer(AssetChannelFilterSerializer):
    """定投计划还可以按创建请求键核对回执。"""

    create_request_id = serializers.UUIDField(required=False)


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
    end_date = SnapshotRangeDateField(required=False, allow_null=True)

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

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Validate partial changes with stored companion fields, clearing obsolete end terms."""

        def value(key: str) -> Any:
            return attrs.get(key, getattr(self.instance, key, None))

        frequency = value("frequency")
        if frequency != SIPPlan.Frequency.DAILY:
            limit = LAST_MONTHLY_DAY if frequency == SIPPlan.Frequency.MONTHLY else DAYS_PER_WEEK
            day = value("deduction_day")
            if day is None or not 1 <= day <= limit:
                raise serializers.ValidationError(
                    {"deduction_day": f"扣款日须在 1 至 {limit} 之间"}
                )
        end_type = value("end_type")
        for field, mode in (("end_count", "by_count"), ("end_date", "by_date")):
            if end_type == mode:
                if value(field) is None:
                    raise serializers.ValidationError({field: "请填写所选结束条件"})
            elif attrs.get(field) is not None:
                raise serializers.ValidationError({field: "与所选结束条件不匹配"})
            else:
                attrs[field] = None
        if end_type == "by_date" and value("end_date") < value("start_date"):
            raise serializers.ValidationError({"end_date": "截止日不能早于起始日"})
        return attrs


class SIPCreateSerializer(SIPTermsSerializer):
    """Creation also binds the asset, owner channel and original cycle anchor."""

    asset_code = serializers.CharField(max_length=8)
    channel_id = serializers.IntegerField(min_value=1)
    start_date = SnapshotRangeDateField()

    def validate_start_date(self, value: date) -> date:
        """Accept historical starts from the ledger's supported lower bound."""
        if value < date(2000, 1, 1):
            raise serializers.ValidationError("起始日不能早于 2000-01-01")
        return value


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
