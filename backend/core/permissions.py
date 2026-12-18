"""Session ownership guard shared by authenticated DRF endpoints."""

from typing import TYPE_CHECKING

from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request

if TYPE_CHECKING:
    from rest_framework.views import APIView

USER_HEADER = "X-User-Id"


class SameSessionUser(permissions.IsAuthenticated):
    """默认先验证登录状态，再核对请求发起页面的账号。"""

    def has_permission(self, request: Request, view: "APIView") -> bool:
        """认证仍由 Django 会话负责，客户端编号不参与选择用户。"""
        authenticated = super().has_permission(request, view)
        owner = request.headers.get(USER_HEADER)
        if not authenticated and owner is None:
            return False
        # 带编号的页面曾经登录过，另一标签页可能刚退出，还未登录下一个账号。
        if not authenticated or owner != str(request.user.pk):
            raise PermissionDenied(
                {"code": "session_user_changed", "detail": "登录账号已变化，请刷新页面"}
            )
        return True
