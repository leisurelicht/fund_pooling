"""收益分析的区间、走势图和月度统计。"""

from typing import Any

from rest_framework import serializers

from analytics.services import RANGES, GainPoint


class PerformanceQuerySerializer(serializers.Serializer[Any]):
    """按上海业务日向前取最近若干天或全部历史。"""

    range = serializers.ChoiceField(choices=list(RANGES), default="all")


class GainPointSerializer(serializers.Serializer[Any]):
    """按快照日期返回收益明细及缺少的行情数量。"""

    date = serializers.DateField()
    total_gain = serializers.DecimalField(max_digits=21, decimal_places=2, allow_null=True)
    holding_gain = serializers.DecimalField(max_digits=20, decimal_places=2, allow_null=True)
    realized_gain = serializers.DecimalField(max_digits=20, decimal_places=2)
    missing_price = serializers.IntegerField(min_value=0)
    missing_fx = serializers.IntegerField(min_value=0)
    estimated = serializers.BooleanField()

    def to_representation(self, instance: GainPoint) -> dict[str, Any]:
        """日结金额已精确到分，长序列无需逐字段重新量化。"""
        return {
            "date": instance.date.isoformat(),
            "total_gain": f"{instance.total_gain:.2f}" if instance.total_gain is not None else None,
            "holding_gain": (
                f"{instance.holding_gain:.2f}" if instance.holding_gain is not None else None
            ),
            "realized_gain": f"{instance.realized_gain:.2f}",
            "missing_price": instance.missing_price,
            "missing_fx": instance.missing_fx,
            "estimated": instance.estimated,
        }


class MonthGainSerializer(serializers.Serializer[Any]):
    """显示选中区间的实际月内起止日和不可计算的天数。"""

    start = serializers.DateField()
    end = serializers.DateField()
    gain = serializers.DecimalField(max_digits=16, decimal_places=2, allow_null=True)
    unavailable_days = serializers.IntegerField(min_value=0)
    estimated = serializers.BooleanField()


class PerformanceSerializer(serializers.Serializer[Any]):
    """历史收益分析。"""

    points = GainPointSerializer(many=True)
    months = MonthGainSerializer(many=True)
