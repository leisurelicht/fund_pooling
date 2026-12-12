"""持仓管理的 DRF 序列化器。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from rest_framework import serializers

from portfolio.domain.applications import expected_confirm_date
from portfolio.domain.sips import DAYS_PER_WEEK, LAST_MONTHLY_DAY, Period, PlanRow
from portfolio.models import Asset, AssetPrice, Channel, DailySnapshot, SIPPlan, Transaction

TWO_DECIMAL_PERCENT_PATTERN = r"^-?[0-9]+\.[0-9]{2}$"
MAX_RECALCULATION_DAYS = 365


class SnapshotRangeDateField(serializers.DateField):
    """Require a full YYYY-MM-DD calendar date on the range endpoint."""

    def to_internal_value(self, value: Any) -> date:
        """Reject compact dates, week dates and unpadded months or days."""
        parsed = super().to_internal_value(value)
        if value != parsed.isoformat():
            raise serializers.ValidationError("请填写有效日期 YYYY-MM-DD")
        return parsed


class SnapshotRangeSerializer(serializers.Serializer[Any]):
    """Inclusive date bounds selected by the owner of the book."""

    from_date = SnapshotRangeDateField()
    to_date = SnapshotRangeDateField()

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Limit the number of calendar days before opening a write transaction."""
        days = (attrs["to_date"] - attrs["from_date"]).days + 1
        if days < 1:
            raise serializers.ValidationError({"to_date": "结束日期不能早于开始日期"})
        if days > MAX_RECALCULATION_DAYS:
            raise serializers.ValidationError({"to_date": "重算区间最多包含 365 天（含首尾）"})
        return attrs


class SkippedDaySerializer(serializers.Serializer[Any]):
    """The date and reason shown for an unsuccessful day."""

    date = serializers.DateField()
    reason = serializers.CharField()


class RecalculateResultSerializer(serializers.Serializer[Any]):
    """Chronological accounting of the selected days."""

    recalculated = serializers.ListField(child=serializers.DateField())
    skipped = SkippedDaySerializer(many=True)
    total = serializers.IntegerField()


class AssetSerializer(serializers.ModelSerializer[Asset]):
    """资产字典的序列化器。"""

    class Meta:
        """资产全字段序列化。"""

        model = Asset
        fields = [
            "code",
            "name",
            "type",
            "currency",
            "market",
            "is_listed",
            "manager",
            "risk_level",
            "status",
        ]
        read_only_fields = ["status"]
        # The create endpoint resolves competing inserts against the unique database key.
        extra_kwargs: dict[str, Any] = {"code": {"validators": []}}


class ChannelSerializer(serializers.ModelSerializer[Channel]):
    """渠道的列表与详情字段。

    ``is_default`` / ``is_archived`` 保持可写，否则 PATCH 无法改默认或归档；
    两者的一致性（默认必须指向未归档渠道）由 ``validate`` 与视图的顺延逻辑共同保证。
    """

    class Meta:
        """渠道全字段序列化（id 由 DRF 自动只读）。"""

        model = Channel
        fields = ["id", "name", "type", "is_default", "is_archived"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """拒绝「归档 + 默认」组合，以及直接取消默认（会让用户没有默认渠道）。"""
        instance = self.instance
        is_archived = attrs.get("is_archived", instance.is_archived if instance else False)
        if attrs.get("is_default") is True and is_archived:
            raise serializers.ValidationError(
                {"is_default": "已归档的渠道不能设为默认，请先取消归档"}
            )
        if attrs.get("is_default") is False and instance is not None and instance.is_default:
            raise serializers.ValidationError(
                {"is_default": "默认渠道不能直接取消，请将其他渠道设为默认"}
            )
        return attrs


class SummarySerializer(serializers.Serializer[Any]):
    """总览接口响应结构，供 drf-spectacular 生成 OpenAPI schema。

    本身不参与序列化——SummaryView 手写 dict 返回，只用它声明 schema。
    """

    total_market_value = serializers.DecimalField(max_digits=20, decimal_places=2)
    daily_gain = serializers.DecimalField(max_digits=14, decimal_places=2, allow_null=True)
    daily_gain_pct = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True)
    daily_gain_reason = serializers.CharField(max_length=64, allow_blank=True, allow_null=True)
    total_gain = serializers.DecimalField(max_digits=20, decimal_places=2)
    total_gain_pct = serializers.RegexField(TWO_DECIMAL_PERCENT_PATTERN, allow_null=True)
    cost_basis = serializers.DecimalField(max_digits=20, decimal_places=2)
    in_transit = serializers.DecimalField(max_digits=14, decimal_places=2)
    holding_days = serializers.IntegerField(min_value=0)
    annualized_return = serializers.RegexField(r"^-?[0-9]+\.[0-9]{4}$", allow_null=True)
    price_as_of = serializers.DateField(allow_null=True)
    fx_as_of = serializers.DateField(allow_null=True)
    calendar_expired = serializers.BooleanField()
    price_missing = serializers.IntegerField(min_value=0)
    fx_missing = serializers.IntegerField(min_value=0)


class PositionSerializer(serializers.Serializer[Any]):
    """持仓行序列化器，字段与架构 §5.5 对齐。

    金额/份额/价格全部序列化为字符串（Decimal），null 表示缺失（非 0）。
    """

    asset_code = serializers.CharField(max_length=8)
    asset_name = serializers.CharField(max_length=128)
    asset_type = serializers.CharField(max_length=16)
    channel_id = serializers.IntegerField(allow_null=True)
    channel_name = serializers.CharField(max_length=64, allow_null=True)
    venue = serializers.CharField(max_length=16)
    currency = serializers.CharField(max_length=3)
    shares = serializers.DecimalField(max_digits=18, decimal_places=4)
    available_shares = serializers.DecimalField(max_digits=18, decimal_places=4)
    cost_per_share = serializers.DecimalField(max_digits=18, decimal_places=4, allow_null=True)
    remaining_cost = serializers.DecimalField(max_digits=20, decimal_places=2)
    remaining_cost_original = serializers.DecimalField(max_digits=20, decimal_places=2)
    cost_fx_rate = serializers.DecimalField(max_digits=18, decimal_places=6, allow_null=True)
    latest_price = serializers.DecimalField(max_digits=12, decimal_places=4, allow_null=True)
    price_date = serializers.CharField(max_length=10, allow_null=True)
    valuation_fx_rate = serializers.DecimalField(max_digits=18, decimal_places=6, allow_null=True)
    valuation_fx_date = serializers.DateField(allow_null=True)
    market_value = serializers.DecimalField(max_digits=20, decimal_places=2, allow_null=True)
    market_value_original = serializers.DecimalField(
        max_digits=20, decimal_places=2, allow_null=True
    )
    holding_gain = serializers.DecimalField(max_digits=20, decimal_places=2, allow_null=True)
    holding_gain_pct = serializers.RegexField(TWO_DECIMAL_PERCENT_PATTERN, allow_null=True)
    cumulative_gain_pct = serializers.RegexField(TWO_DECIMAL_PERCENT_PATTERN, allow_null=True)
    realized_gain = serializers.DecimalField(max_digits=20, decimal_places=2)
    holding_days = serializers.IntegerField(min_value=0)
    weight = serializers.DecimalField(max_digits=5, decimal_places=2, allow_null=True)
    fee_total = serializers.DecimalField(max_digits=18, decimal_places=2, allow_null=True)
    missing_fee_count = serializers.IntegerField(min_value=0)


class PositionTotalsSerializer(serializers.Serializer[Any]):
    """持仓 totals，作为分页响应的附加字段。"""

    count = serializers.IntegerField(min_value=0)
    market_value = serializers.DecimalField(max_digits=20, decimal_places=2)
    remaining_cost = serializers.DecimalField(max_digits=20, decimal_places=2)
    holding_gain = serializers.DecimalField(max_digits=20, decimal_places=2)
    holding_gain_pct = serializers.RegexField(TWO_DECIMAL_PERCENT_PATTERN, allow_null=True)
    realized_gain = serializers.DecimalField(max_digits=20, decimal_places=2)
    missing_price = serializers.IntegerField(min_value=0)
    missing_fx = serializers.IntegerField(min_value=0)


class ChannelSubtotalSerializer(serializers.Serializer[Any]):
    """Subtotal for a whole channel on the current page."""

    channel_id = serializers.IntegerField()
    channel_name = serializers.CharField()
    subtotal = PositionTotalsSerializer()


class PositionPaginatedResponseSerializer(serializers.Serializer[Any]):
    """持仓分页响应信封，供 drf-spectacular 生成正确的 OpenAPI schema。

    PositionListView 手写分页结构（count/next/previous/results/totals），
    不用 DRF 默认的 ``PageNumberPagination`` 序列化路径。
    """

    count = serializers.IntegerField(min_value=0)
    next = serializers.CharField(allow_null=True)
    previous = serializers.CharField(allow_null=True)
    empty_reason = serializers.ChoiceField(
        choices=[
            "closed_hidden",
            "in_transit",
            "no_settled_shares",
            "no_transactions",
            "no_active_channel",
        ],
        required=False,
        help_text="仅空列表返回，用于区分隐藏的零份额、在途、已有流水、首次记账与尚无可用渠道。",
    )
    channel_groups = ChannelSubtotalSerializer(many=True, required=False)
    results = PositionSerializer(many=True)
    totals = PositionTotalsSerializer()


class SyncPricesResponseSerializer(serializers.Serializer[Any]):
    """手工同步价格的响应结构。"""

    price = serializers.DictField()
    fx = serializers.DictField()
    as_of = serializers.DateTimeField()


class TransactionRowSerializer(serializers.ModelSerializer[Transaction]):
    """A posted ledger entry with its asset, channel, currency and venue."""

    asset_code = serializers.CharField(source="asset.code")
    asset_name = serializers.CharField(source="asset.name")
    asset_type = serializers.CharField(source="asset.type")
    currency = serializers.CharField(source="asset.currency")
    channel_name = serializers.CharField(source="channel.name")

    version = serializers.DateTimeField(source="updated_at", read_only=True)
    expected_confirm_date = serializers.SerializerMethodField()

    def get_expected_confirm_date(self, obj: Transaction) -> date | None:
        """Estimate pending subscription confirmation from its effective application date."""
        if obj.type == "buy" and obj.venue == "otc" and obj.status == "pending":
            return expected_confirm_date(obj.asset, obj.effective_application_date)
        return None

    class Meta:
        """Transaction facts used by the entry confirmation and asset detail."""

        model = Transaction
        fields = [
            "id",
            "asset_code",
            "asset_name",
            "asset_type",
            "currency",
            "channel_id",
            "channel_name",
            "venue",
            "type",
            "trade_date",
            "status",
            "amount",
            "shares",
            "nav",
            "fee",
            "fx_rate",
            "source",
            "notes",
            "confirm_date",
            "sip_plan_id",
            "effective_application_date",
            "expected_confirm_date",
            "version",
            "confirmed_amount",
            "net_proceeds",
            "transfer_group",
            "realized_gain",
            "failed_on",
        ]


class PriceSerializer(serializers.ModelSerializer[AssetPrice]):
    """One dated price in the asset's own currency."""

    class Meta:
        """Price history fields."""

        model = AssetPrice
        fields = ["date", "price", "kind", "source"]


class AssetDetailSerializer(serializers.Serializer[dict[str, Any]]):
    """Asset-level prices, positions, recent transactions and scoped investor return."""

    prices = serializers.DictField(child=PriceSerializer(many=True))
    holdings = PositionSerializer(many=True, allow_null=True)
    recent_transactions = TransactionRowSerializer(many=True)
    annualized_return = serializers.CharField(allow_null=True)

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        """Keep the same public asset fields as the catalog."""
        return {**AssetSerializer().get_fields(), **super().get_fields()}


class SnapshotSerializer(serializers.ModelSerializer[DailySnapshot]):
    """Persisted CNY values and the reason for any missing daily return."""

    class Meta:
        """Public fields of a single daily result."""

        model = DailySnapshot
        fields = (
            "date",
            "total_market_value",
            "remaining_cost",
            "holding_gain",
            "realized_gain",
            "in_transit",
            "net_inflow",
            "daily_gain",
            "daily_gain_pct",
            "daily_gain_reason",
            "missing_price",
            "missing_fx",
        )


class SIPPlanFilterSerializer(serializers.Serializer[Any]):
    """补记录入按资产和渠道筛选。保存后可按 ID 打开卡片所在页。"""

    asset_code = serializers.CharField(required=False, max_length=8)
    channel_id = serializers.IntegerField(required=False, min_value=1)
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
    channel_name = serializers.CharField(source="plan.channel.name")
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
