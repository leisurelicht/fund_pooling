"""Overview and paginated position responses."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from .common import TWO_DECIMAL_PERCENT_PATTERN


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
    cost_basis = serializers.DecimalField(
        max_digits=20,
        decimal_places=2,
        help_text="全部剩余持仓的人民币成本，含缺价或缺估值汇率的持仓，不含在途资金。",
    )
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
