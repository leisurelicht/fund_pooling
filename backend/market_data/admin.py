"""公共资产、产品公告、行情及交易日历管理。"""

from django.contrib import admin
from django.http import HttpRequest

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
class AssetAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """基金与股票字典。"""

    list_display = ("code", "name", "type", "currency", "market", "is_listed", "status")
    list_filter = ("type", "currency", "market", "is_listed", "status")
    search_fields = ("code", "name")
    ordering = ("code",)
    list_per_page = 50
    inlines = (AssetRuleInline,)


class QuoteAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """行情写入必须经过共享的事务和快照修复流程，后台仅供核查。"""

    def has_add_permission(self, request: HttpRequest) -> bool:
        """新增由同步任务或手工行情接口处理。"""
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: AssetPrice | FxRate | None = None
    ) -> bool:
        """禁止直接改写行情值或来源。"""
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: AssetPrice | FxRate | None = None
    ) -> bool:
        """禁止单条和批量删除绕开来源检查。"""
        return False


@admin.register(AssetPrice)
class AssetPriceAdmin(QuoteAdmin):
    """只读价格快照。"""

    list_display = ("asset", "date", "kind", "price", "source")
    list_filter = ("kind", "source", "date")
    search_fields = ("asset__code", "asset__name")
    date_hierarchy = "date"
    ordering = ("-date", "asset")
    list_per_page = 50


@admin.register(FxRate)
class FxRateAdmin(QuoteAdmin):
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
