"""PostgreSQL transaction boundaries for multi-query projections."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection, transaction


@contextmanager
def consistent_read() -> Iterator[None]:
    """Keep the main query, prefetches and serialization on a single committed version."""
    if not connection.get_autocommit():
        # An enclosing transaction owns its isolation level and may already have
        # executed statements. Never turn a write transaction into a read-only one.
        yield
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield
