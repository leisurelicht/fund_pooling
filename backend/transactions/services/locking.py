"""Keep a single lock order for writes: owner, associated plan, then orders by primary key."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from accounts.locks import locked_book
from core.errors import ConflictError, InvalidInputError, MissingRecordError
from sips.models import SIPPlan
from transactions.models import Transaction


@contextmanager
def locked_book_and_plan(user_id: int, pk: int) -> Iterator[tuple[Transaction, SIPPlan | None]]:
    """Resolve the true plan under the book lock; multi-order operations lock their own sets."""
    with locked_book(user_id) as user:
        try:
            ref = Transaction.objects.get(pk=pk, user=user)
            plan = None
            if ref.sip_plan_id and ref.source == Transaction.Source.SIP:
                plan = SIPPlan.objects.select_for_update().get(
                    pk=ref.sip_plan_id, user=user, asset_id=ref.asset_id, channel_id=ref.channel_id
                )
        except (Transaction.DoesNotExist, SIPPlan.DoesNotExist) as exc:
            raise MissingRecordError("找不到该账本的交易或关联计划") from exc
        yield ref, plan


@contextmanager
def locked_order(user_id: int, pk: int) -> Iterator[tuple[Transaction, SIPPlan | None]]:
    """Hold the single order through validation, mutations and receipt construction."""
    with locked_book_and_plan(user_id, pk) as (ref, plan):
        order = Transaction.objects.select_for_update().get(user_id=ref.user_id, pk=pk)
        yield order, plan


def check_version(order: Transaction, data: dict[str, Any], *, required: bool) -> None:
    """Fills changing a deferred balance require a key and the version viewed by the user."""
    if required and not (data.get("client_request_id") and data.get("version")):
        raise InvalidInputError("登记部分成交或后续结果须提供回单幂等键和原申请版本")
    if "version" in data and data["version"] != order.updated_at:
        raise ConflictError("原申请已更新，请重新核对最新回单和待办理份额")
