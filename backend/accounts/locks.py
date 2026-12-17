"""Shared owner lock for operations spanning multiple tables in a personal ledger."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.contrib.auth.models import User
from django.db import models, transaction


def lock_user(user_id: int) -> User:
    """在事务内先锁定用户，串行化渠道与账本写入。"""
    return User.objects.select_for_update().get(pk=user_id)


@contextmanager
def locked_book(user_id: int) -> Iterator[User]:
    """Hold the owner lock through validation, all related writes and receipt construction."""
    with transaction.atomic():
        yield lock_user(user_id)


@contextmanager
def locked_book_selection[T: models.Model](
    queryset: models.QuerySet[T],
) -> Iterator[tuple[models.QuerySet[T], list[User]]]:
    """批量操作先固定选中记录，再按主键顺序锁定所有所属账本，避免交叉等待。"""
    with transaction.atomic():
        rows = list(queryset.values_list("pk", "user_id"))
        owners = [lock_user(pk) for pk in sorted({user_id for _, user_id in rows})]
        yield queryset.filter(pk__in=[pk for pk, _ in rows]), owners
