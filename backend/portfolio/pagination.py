"""持仓按资产行或完整渠道分页，合计始终对应全部持仓。"""

from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.response import Response

from portfolio.serializers import (
    ChannelSubtotalSerializer,
    PositionSerializer,
    PositionTotalsSerializer,
)
from portfolio.services.positions import PositionListing


class PositionPagination(PageNumberPagination):
    """渠道模式每页一个渠道，资产模式允许指定每页行数。"""

    page_size = 20
    page_size_query_param: str | None = "page_size"
    max_page_size = 100

    def response(self, request: Request, listing: PositionListing) -> Response:
        """不跨页拆分同一渠道，保持两种模式的结果行结构一致。"""
        groups = None
        if listing.groups is not None:
            self.page_size = 1
            self.page_size_query_param = None
            groups = self.paginate_queryset(listing.groups, request) or []
            rows = [row for group in groups for row in group.rows]
        else:
            rows = self.paginate_queryset(listing.rows, request) or []
        result = self.get_paginated_response(PositionSerializer(rows, many=True).data)
        result.data["totals"] = PositionTotalsSerializer(listing.totals).data
        if groups is not None:
            result.data["channel_groups"] = ChannelSubtotalSerializer(groups, many=True).data
        if listing.empty_reason:
            result.data["empty_reason"] = listing.empty_reason
        return result
