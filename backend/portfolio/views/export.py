"""以一笔原始申请为一行导出账本，保留交易流水中的平台结果。"""

import csv
import json
from codecs import BOM_UTF8
from decimal import Decimal

from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.views import APIView

from portfolio.api import current_user
from portfolio.domain.ledger import proceeds
from portfolio.domain.ledger_writes import lock_book
from portfolio.domain.valuation import SHANGHAI
from portfolio.models import Transaction
from portfolio.transactions.queries import TransactionListRowSerializer, transaction_rows

_COLUMNS = (
    "trade_date",
    "asset_code",
    "asset_name",
    "type",
    "venue",
    "channel_name",
    "amount",
    "currency",
    "fx_rate",
    "shares",
    "nav",
    "fee",
    "status",
    "notes",
    "created_at",
    "confirmed_amount",
    "refund_amount",
    "failed_on",
    "net_proceeds",
)


def _text(value: str) -> str:
    # csv.writer 负责分隔符、引号和换行。表格软件还可能把文本当作公式执行。
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _fx_rate(tx: Transaction) -> Decimal | str:
    fills = list(tx.receipts.all())
    if not fills:
        return tx.fx_rate
    if all(fill.fx_rate == fills[0].fx_rate for fill in fills):
        return fills[0].fx_rate
    # 同一申请合并为一行。异率回单不能用申请汇率或舍入后的平均值折算，
    # 按成交顺序把每笔汇率和对应的原币净款放入同一 CSV 单元格。
    return json.dumps(
        [
            {
                "confirm_date": fill.confirm_date.isoformat(),
                "amount": str(fill.amount),
                "fee": str(fill.fee) if fill.fee is not None else None,
                "net_proceeds": str(proceeds(fill)),
                "fx_rate": str(fill.fx_rate),
            }
            for fill in fills
        ],
        separators=(",", ":"),
    )


def _row(tx: Transaction, ledger: TransactionListRowSerializer) -> tuple[object, ...]:
    redemption = tx.type == Transaction.Type.SELL and tx.venue == Transaction.Venue.OTC
    return (
        tx.trade_date,
        _text(tx.asset.code),
        _text(tx.asset.name),
        tx.type,
        tx.venue,
        _text(tx.channel.name),
        ledger.get_amount(tx),
        _text(tx.asset.currency),
        _fx_rate(tx) if redemption else tx.fx_rate,
        tx.shares,
        ledger.get_nav(tx),
        ledger.get_fee(tx),
        tx.status,
        _text(tx.notes),
        timezone.localtime(tx.created_at, SHANGHAI).isoformat(),
        ledger.get_confirmed_amount(tx),
        ledger.get_refund_amount(tx),
        tx.failed_on,
        ledger.get_net_proceeds(tx) if redemption else None,
    )


class CSVRenderer(JSONRenderer):
    """兼容只接受 CSV 的下载请求。成功时直接写附件，异常仍按 DRF 处理。"""

    media_type = "text/csv"
    format = "csv"


class ExportTransactionsView(APIView):
    """按流水默认顺序导出当前用户所有状态的交易，不套用分页和筛选。"""

    permission_classes = [permissions.IsAuthenticated]
    renderer_classes = [JSONRenderer, CSVRenderer]

    @extend_schema(responses={(200, "text/csv"): OpenApiTypes.BINARY})
    @transaction.atomic
    def get(self, request: Request) -> HttpResponse:
        """保持跨批次的申请及回单一致，金额始终为原币十进制。"""
        user = lock_book(current_user(request).pk)
        today = timezone.localdate(timezone=SHANGHAI)
        response = HttpResponse(
            content_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="transactions_{today}.csv"',
                "Cache-Control": "private, no-store",
                "X-User-Id": str(user.pk),
            },
        )
        response.write(BOM_UTF8)
        writer = csv.writer(response)
        writer.writerow(_COLUMNS)
        ledger = TransactionListRowSerializer()
        for tx in transaction_rows(user).iterator(chunk_size=500):
            writer.writerow(_row(tx, ledger))
        return response
