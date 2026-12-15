"""Shared request and pagination helpers for portfolio endpoints."""

import hashlib
import json
from typing import Any, cast

from django.contrib.auth.models import User
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request


def current_user(request: Request) -> User:
    """当前登录用户（permission_classes 已保证不是匿名）。"""
    return cast(User, request.user)


def fingerprint(data: dict[str, Any]) -> str:
    """Keep normalized submitted facts so an omitted field remains distinct on a keyed retry."""
    facts = {k: v for k, v in data.items() if k not in {"client_request_id", "version"}}
    normalized = json.dumps(facts, sort_keys=True, default=str)
    return hashlib.sha256(normalized.encode()).hexdigest()


class LedgerPagination(PageNumberPagination):
    """账本流水、定投页和补记入口共用的分页上限。"""

    page_size_query_param = "page_size"
    max_page_size = 100
