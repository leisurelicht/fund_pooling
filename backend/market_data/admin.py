"""公共资产、产品公告、行情及交易日历管理。"""

from django.contrib import admin
from django.http import HttpRequest

from core.admin import ReadOnlyAdmin, VersionedAdmin
from market_data.models import Asset, AssetPrice, AssetRule, FxRate, TradingHoliday


class AssetRuleInline(admin.StackedInline):  # type: ignore[type-arg]
    """在资产后台追加公告版本，历史版本保留供当日重放。"""

    model = AssetRule
    extra = 0
    can_delete = False

    def has_change_permission(self, request: HttpRequest, obj: Asset | None = None) -> bool:
        """现有版本只读，新版本通过新增行录入。"""
        return False


@admin.register(Asset)
class AssetAdmin(VersionedAdmin):
    """基金与股票字典。"""

    list_display = ("code", "name", "type", "currency", "market", "is_listed", "status")
    list_filter = ("type", "currency", "market", "is_listed", "status")
    search_fields = ("code", "name")
    ordering = ("code",)
    list_per_page = 50
    inlines = (AssetRuleInline,)

    def get_readonly_fields(
        self, request: HttpRequest, obj: Asset | None = None
    ) -> tuple[str, ...]:
        """状态和市场变更会锁定关联计划，不能同时改唯一代码阻塞扣款的外键检查。"""
        return ("code",) if obj else ()


@admin.register(AssetPrice)
class AssetPriceAdmin(ReadOnlyAdmin):
    """只读价格快照。"""

    list_display = ("asset", "date", "kind", "price", "source")
    list_filter = ("kind", "source", "date")
    search_fields = ("asset__code", "asset__name")
    date_hierarchy = "date"
    ordering = ("-date", "asset")
    list_per_page = 50


@admin.register(FxRate)
class FxRateAdmin(ReadOnlyAdmin):
    """汇率快照（只读）。"""

    list_display = ("date", "base", "quote", "rate", "source")
    list_filter = ("source", "date")
    date_hierarchy = "date"
    ordering = ("-date",)
    list_per_page = 50


@admin.register(TradingHoliday)
class TradingHolidayAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """工作日但休市的日子（春节、国庆等）。"""

    list_display = ("date", "name")
    search_fields = ("name",)
    ordering = ("date",)
    list_per_page = 100
