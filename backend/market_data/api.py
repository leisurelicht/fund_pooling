"""Resolve catalog codes consistently in public quotes and personal asset details."""

from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework.request import Request

from market_data.models import Asset

# Match the browser's unreserved, non-dot segments. Other codes travel as query values.
ASSET_CODE_PATH = r"(?P<code>(?!\.{1,2}/)[A-Za-z0-9._~-]+)"


def get_asset(request: Request, code: str | None) -> Asset:
    """Preserve exact path or query codes, excluding NUL which PostgreSQL rejects."""
    if code is None:
        code = request.query_params.get("code")
    if not code or "\x00" in code:
        raise Http404
    return get_object_or_404(Asset, code=code)
