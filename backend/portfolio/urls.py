"""持仓管理的 API 路由（挂载在 ``/api/portfolio/`` 下）。"""

from django.urls import path, re_path

from portfolio.transactions.confirm import TransactionConfirmView
from portfolio.transactions.corporate_actions import HoldingOptionsView
from portfolio.transactions.detail import TransactionDetailView
from portfolio.transactions.entry import EntryRateView
from portfolio.transactions.listing import TransactionListView
from portfolio.transactions.transfer import TransferCreateView
from portfolio.transactions.void import (
    TransactionRestoreView,
    TransactionVoidView,
)
from portfolio.views import (
    AssetDetailByCodeView,
    AssetDetailView,
    AssetListCreateView,
    AssetPriceListView,
    AssetPriceRangeByCodeView,
    AssetPriceRangeView,
    ChannelDetailView,
    ChannelListCreateView,
    DataClearView,
    DataStatsView,
    ExportTransactionsView,
    FxRateView,
    PositionListView,
    SettingsView,
    SIPPlanListView,
    SIPPlanUpdateView,
    SnapshotListView,
    SnapshotRecalculateView,
    SummaryView,
    SyncPricesView,
)

app_name = "portfolio"

urlpatterns = [
    path("settings/", SettingsView.as_view(), name="settings"),
    path("data/stats/", DataStatsView.as_view(), name="data-stats"),
    path("data/clear/", DataClearView.as_view(), name="data-clear"),
    path("export/transactions/", ExportTransactionsView.as_view(), name="export-transactions"),
    path("fx-rates/", FxRateView.as_view(), name="fx-rate-list"),
    path("summary/", SummaryView.as_view(), name="summary"),
    path("snapshots/", SnapshotListView.as_view(), name="snapshot-list"),
    path("snapshots/recalculate/", SnapshotRecalculateView.as_view(), name="snapshot-recalculate"),
    path("sip-plans/", SIPPlanListView.as_view(), name="sip-plan-list"),
    path("sip-plans/<int:pk>/", SIPPlanUpdateView.as_view(), name="sip-plan-update"),
    path("positions/", PositionListView.as_view(), name="position-list"),
    path("asset-detail/", AssetDetailByCodeView.as_view(), name="asset-detail-by-code"),
    path("asset-detail/price-list/", AssetPriceListView.as_view(), name="asset-price-list"),
    path(
        "asset-detail/prices/",
        AssetPriceRangeByCodeView.as_view(),
        name="asset-prices-by-code",
    ),
    path("assets/", AssetListCreateView.as_view(), name="asset-list"),
    path("assets/sync/", SyncPricesView.as_view(), name="asset-sync"),
    re_path(
        r"^assets/(?P<code>[\s\S]+)/prices/$", AssetPriceRangeView.as_view(), name="asset-prices"
    ),
    # Previously issued paths can contain encoded slashes or newlines in a catalog code.
    re_path(r"^assets/(?P<code>[\s\S]+)/$", AssetDetailView.as_view(), name="asset-detail"),
    path("transactions/", TransactionListView.as_view(), name="transaction-create"),
    path("transactions/transfer/", TransferCreateView.as_view(), name="transaction-transfer"),
    path("transactions/entry-rate/", EntryRateView.as_view(), name="entry-rate"),
    path("transactions/holding-options/", HoldingOptionsView.as_view(), name="holding-options"),
    path(
        "transactions/<int:pk>/confirm/",
        TransactionConfirmView.as_view(),
        name="transaction-confirm",
    ),
    path("transactions/<int:pk>/", TransactionDetailView.as_view(), name="transaction-detail"),
    path("transactions/<int:pk>/void/", TransactionVoidView.as_view(), name="transaction-void"),
    path(
        "transactions/<int:pk>/restore/",
        TransactionRestoreView.as_view(),
        name="transaction-restore",
    ),
    path("channels/", ChannelListCreateView.as_view(), name="channel-list"),
    path("channels/<int:pk>/", ChannelDetailView.as_view(), name="channel-detail"),
]
