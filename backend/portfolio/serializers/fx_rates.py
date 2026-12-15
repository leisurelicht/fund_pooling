"""校验共享的人民币正向汇率。"""

from datetime import date
from decimal import Decimal
from typing import Any

from django.utils import timezone
from rest_framework import serializers

from portfolio.domain.valuation import SHANGHAI
from portfolio.models import FxRate

from .common import SnapshotRangeDateField


class FxPairSerializer(serializers.Serializer[Any]):
    """按一单位外币折合多少人民币存储，不接受反向或同币种报价。"""

    base = serializers.RegexField(r"^[A-Z]{3}$", max_length=3, trim_whitespace=False)
    quote = serializers.RegexField(r"^CNY$", max_length=3, trim_whitespace=False)

    def validate_base(self, value: str) -> str:
        """人民币按固定比例 1 估值。"""
        if value == "CNY":
            raise serializers.ValidationError("请选择人民币以外的币种")
        return value


class FxRateKeySerializer(FxPairSerializer):
    """删除必须精确指定币种对和自然日。"""

    date = SnapshotRangeDateField()


class FxRateWriteSerializer(FxRateKeySerializer):
    """手工值与自动来源使用相同的六位小数精度。"""

    rate = serializers.DecimalField(max_digits=18, decimal_places=6, min_value=Decimal("0.000001"))

    def validate_date(self, value: date) -> date:
        """只接收上海当天及以前的实际汇率。"""
        if value > timezone.localdate(timezone=SHANGHAI):
            raise serializers.ValidationError("汇率日期不能晚于今天")
        return value


class FxRateSerializer(serializers.ModelSerializer[FxRate]):
    """列表和手工写入回执共用同一格式。"""

    class Meta:
        """汇率用十进制字符串表示。"""

        model = FxRate
        fields = ("date", "base", "quote", "rate", "source")
        read_only_fields = fields
