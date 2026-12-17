"""以一笔原始申请为一行导出账本，保留交易流水中的平台结果。"""

import csv
from codecs import BOM_UTF8

from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.views import APIView

from accounts.locks import locked_book
from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from market_data.calendar import SHANGHAI
from transactions.services.export import export_rows


class CSVRenderer(JSONRenderer):
    """兼容只接受 CSV 的下载请求。成功时直接写附件，异常仍按 DRF 处理。"""

    media_type = "text/csv"
    format = "csv"


class ExportTransactionsView(APIView):
    """按流水默认顺序导出当前用户所有状态的交易，不套用分页和筛选。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]
    renderer_classes = [JSONRenderer, CSVRenderer]

    @extend_schema(
        parameters=[EXPECTED_USER_HEADER], responses={(200, "text/csv"): OpenApiTypes.BINARY}
    )
    def get(self, request: Request) -> HttpResponse:
        """保持跨批次的申请及回单一致，金额始终为原币十进制。"""
        with locked_book(current_user(request).pk) as user:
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
            csv.writer(response).writerows(export_rows(user))
            return response
