"""可信反向代理后的客户端 IP 修正。

`cloudflared` / Caddy / Nginx 在本机回环上把请求转给 Gunicorn 时，
`REMOTE_ADDR` 恒为 `127.0.0.1`，导致访问日志和 DRF 限流无法区分真实来源。

本中间件只在请求来自回环地址（即确实由本机反代转发）时才采信转发头，
因此外部无法通过伪造 `CF-Connecting-IP` / `X-Forwarded-For` 绕过限流。
前提是 Gunicorn 端口只监听 `127.0.0.1`（见 deploy/docker-compose.prod.yml）。
"""

import ipaddress
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.http import HttpRequest, HttpResponseBase

LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "::1"})

# Django 中间件链的下游处理器签名
GetResponse = Callable[[HttpRequest], HttpResponseBase]


def _pick_client_ip(meta: dict[str, Any]) -> str:
    """从转发头里取第一个合法 IP；没有则返回空字符串。"""
    cf_ip = str(meta.get("HTTP_CF_CONNECTING_IP") or "").strip()
    # X-Forwarded-For 可能是 "client, proxy1, proxy2"，取最左边
    xff_ip = str(meta.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    for candidate in (cf_ip, xff_ip):
        if not candidate:
            continue
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            continue
    return ""


class RealIPMiddleware:
    """用反代提供的真实客户端 IP 覆盖 `REMOTE_ADDR`。"""

    def __init__(self, get_response: GetResponse) -> None:
        """保存下游处理链。"""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        """在进入视图前修正 REMOTE_ADDR。"""
        trusted = getattr(settings, "TRUSTED_PROXY_IPS", LOOPBACK_ADDRESSES)
        if request.META.get("REMOTE_ADDR") in trusted:
            client_ip = _pick_client_ip(request.META)
            if client_ip:
                request.META["REMOTE_ADDR"] = client_ip
        return self.get_response(request)
