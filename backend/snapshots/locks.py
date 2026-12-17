"""快照写入锁与后台补行情的单账本互斥。"""

from collections.abc import Iterator
from contextlib import contextmanager

from django.contrib.auth.models import User
from django.db import connection

from accounts.locks import lock_user
from market_data.services.quotes import lock_market_data


def lock_snapshot_book(user: User) -> None:
    """Serialize settlement and clearing against quote repairs, then against book writes."""
    lock_market_data(writing=False)
    lock_user(user.pk)


@contextmanager
def quote_worker_lock(user_id: int) -> Iterator[bool]:
    """Keep cron and the web worker from requesting the same gaps concurrently."""
    # Session scope releases on disconnect and needs no open transaction during HTTP.
    # This namespace is independent of the market lock and all book writers.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(18494, %s)", [user_id])
        acquired = bool(cursor.fetchone()[0])
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(18494, %s)", [user_id])
