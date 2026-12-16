"""交易流水、确认、转移、撤销、恢复与导出。"""

from django.urls import path

from transactions.views.confirm import TransactionConfirmView
from transactions.views.detail import TransactionDetailView
from transactions.views.entry import EntryRateView
from transactions.views.export import ExportTransactionsView
from transactions.views.holding_options import HoldingOptionsView
from transactions.views.listing import TransactionListView
from transactions.views.transfer import TransferCreateView
from transactions.views.void import (
    TransactionRestoreView,
    TransactionVoidView,
)

# Django URL namespace.
app_name = "transactions"
urlpatterns = [
    path("export/", ExportTransactionsView.as_view(), name="export"),
    path("", TransactionListView.as_view(), name="list"),
    path("transfer/", TransferCreateView.as_view(), name="transfer"),
    path("entry-rate/", EntryRateView.as_view(), name="entry-rate"),
    path("holding-options/", HoldingOptionsView.as_view(), name="holding-options"),
    path(
        "<int:pk>/confirm/",
        TransactionConfirmView.as_view(),
        name="confirm",
    ),
    path("<int:pk>/", TransactionDetailView.as_view(), name="detail"),
    path("<int:pk>/void/", TransactionVoidView.as_view(), name="void"),
    path(
        "<int:pk>/restore/",
        TransactionRestoreView.as_view(),
        name="restore",
    ),
]
