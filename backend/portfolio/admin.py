"""持仓管理后台注册。

每个模型提供 list_display / list_filter / search_fields。共享字典（Asset / FxRate）
不过滤用户；私有数据全部按 user 过滤。
"""

from django.contrib import admin
from django.http import HttpRequest

from portfolio.models import (
    Asset,
    AssetPrice,
    AssetRule,
    Channel,
    DailySnapshot,
    FxRate,
    SIPPlan,
    TradingHoliday,
    Transaction,
    UserSettings,
)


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


@admin.register(AssetPrice)
class AssetPriceAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """价格快照（只读，由同步任务写入）。"""

    list_display = ("asset", "date", "kind", "price", "source")
    list_filter = ("kind", "source", "date")
    search_fields = ("asset__code", "asset__name")
    autocomplete_fields = ("asset",)
    date_hierarchy = "date"
    ordering = ("-date", "asset")
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """价格由同步任务写入，不提供后台新增。"""
        return False


@admin.register(FxRate)
class FxRateAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """汇率快照（只读）。"""

    list_display = ("date", "base", "quote", "rate", "source")
    list_filter = ("source", "date")
    date_hierarchy = "date"
    ordering = ("-date",)
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """汇率由同步任务写入，不提供后台新增。"""
        return False


@admin.register(Channel)
class ChannelAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """用户渠道管理。"""

    list_display = ("id", "user", "name", "type", "is_default", "is_archived")
    list_filter = ("type", "is_default", "is_archived")
    search_fields = ("user__username", "name")
    autocomplete_fields = ("user",)
    ordering = ("user", "-is_default", "name")
    list_per_page = 50


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """交易流水。"""

    list_display = (
        "id",
        "user",
        "asset",
        "type",
        "venue",
        "trade_date",
        "amount",
        "status",
        "source",
    )
    list_filter = ("type", "venue", "status", "source", "trade_date")
    search_fields = ("user__username", "asset__code", "asset__name", "notes")
    autocomplete_fields = ("user", "asset", "channel")
    date_hierarchy = "trade_date"
    ordering = ("-trade_date", "-created_at")
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """交易由 API 创建，后台不提供手工录入。"""
        return False


@admin.register(SIPPlan)
class SIPPlanAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """定投计划。"""

    list_display = (
        "id",
        "user",
        "asset",
        "channel",
        "amount",
        "frequency",
        "deduction_day",
        "on_non_trading",
        "start_date",
        "status",
    )
    list_filter = ("frequency", "on_non_trading", "status")
    search_fields = ("user__username", "asset__code", "asset__name")
    autocomplete_fields = ("user", "asset", "channel")
    ordering = ("-created_at",)
    list_per_page = 50


@admin.register(DailySnapshot)
class DailySnapshotAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """每日资产定格（只读，由结算命令写入）。"""

    list_display = ("user", "date", "pending_close", "total_market_value", "daily_gain")
    list_filter = ("date",)
    search_fields = ("user__username",)
    autocomplete_fields = ("user",)
    date_hierarchy = "date"
    ordering = ("-date",)
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """每日资产定格由结算命令写入，不提供后台新增。"""
        return False


@admin.register(UserSettings)
class UserSettingsAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """用户同步开关。"""

    list_display = (
        "user",
        "price_sync_enabled",
        "fx_sync_enabled",
        "price_synced_at",
        "fx_synced_at",
    )
    search_fields = ("user__username",)
    autocomplete_fields = ("user",)


@admin.register(TradingHoliday)
class TradingHolidayAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """工作日但休市的日子（春节、国庆等）。"""

    list_display = ("date", "name")
    search_fields = ("name",)
    ordering = ("date",)
    list_per_page = 100
