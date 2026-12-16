"""Shared request and pagination helpers for authenticated endpoints."""

from typing import cast

from django.contrib.auth.models import User
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request


def current_user(request: Request) -> User:
    """当前登录用户（permission_classes 已保证不是匿名）。"""
    return cast(User, request.user)


class StandardPagination(PageNumberPagination):
    """分页接口共用的每页条数上限。"""

    page_size_query_param = "page_size"
    max_page_size = 100
