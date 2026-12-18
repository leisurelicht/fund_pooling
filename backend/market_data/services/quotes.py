"""Shared quote writes. Notify consumers synchronously inside the same transaction."""

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from django.db import connection, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.dispatch import Signal

from market_data.models import Asset, AssetPrice, FxRate

# Notify dependents after the write, while the transaction and quote lock are
# still active. A failing receiver rolls back the entire batch.
quotes_changed = Signal()


@dataclass(frozen=True)
class QuoteBatch:
    """Only observations whose values actually changed affect downstream valuations."""

    prices: tuple[AssetPrice, ...] = ()
    rates: tuple[FxRate, ...] = ()
    deleted: bool = False
    # Historical gap downloads only supply missing reference days. Other writes
    # can revise an exact FX rate even when the price is still outstanding.
    revise_rates: bool = True


def _notify(batch: QuoteBatch) -> int:
    count = len(batch.prices) + len(batch.rates)
    if count:
        quotes_changed.send(sender=QuoteBatch, batch=batch)
    return count


def lock_market_data(*, writing: bool, database: BaseDatabaseWrapper = connection) -> None:
    """Prevent a backfill passing between a settlement's quote read and dependency insert."""
    # The same transaction-level lock is shared by all daily settlements; only a quote
    # batch holds it exclusively. Acquire before any account/row locks on both paths.
    function = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
    with database.cursor() as cursor:
        cursor.execute(f"SELECT {function}(18493, 1)")


def _update_quote(record: AssetPrice | FxRate, incoming: AssetPrice | FxRate, field: str) -> bool:
    """Apply manual precedence; a provenance-only update does not invalidate valuation."""
    source, value = incoming.source, getattr(incoming, field)
    if record.source == "manual" and source != "manual":
        return False
    changed = getattr(record, field) != Decimal(value)
    if changed or record.source != source or record.provider != incoming.provider:
        setattr(record, field, value)
        record.source = source
        record.provider = incoming.provider
        record.save(update_fields=[field, "source", "provider"])
    return changed


def _store_price(price: AssetPrice) -> bool:
    """Automatic price feeds only fill missing asset/kind/date combinations."""
    record, created = AssetPrice.objects.get_or_create(
        asset_id=price.asset_id,
        kind=price.kind,
        date=price.date,
        defaults={"price": price.price, "source": price.source, "provider": price.provider},
    )
    return created or (
        price.source != AssetPrice.Source.AUTO and _update_quote(record, price, "price")
    )


def _store_rate(rate: FxRate, *, revise: bool) -> bool:
    """A missing-rate download may have been overtaken by another writer."""
    record, created = FxRate.objects.get_or_create(
        base=rate.base,
        quote=rate.quote,
        date=rate.date,
        defaults={"rate": rate.rate, "source": rate.source, "provider": rate.provider},
    )
    return created or (revise and _update_quote(record, rate, "rate"))


@transaction.atomic
def store_quotes(
    *,
    prices: Iterable[AssetPrice] = (),
    rates: Iterable[FxRate] = (),
    revise_rates: bool = True,
) -> int:
    """Store quotes and repair dependents atomically. Gap fills opt out of rate revisions."""
    lock_market_data(writing=True)
    return _notify(
        QuoteBatch(
            prices=tuple(price for price in prices if _store_price(price)),
            rates=tuple(rate for rate in rates if _store_rate(rate, revise=revise_rates)),
            revise_rates=revise_rates,
        )
    )


class AutomaticPriceError(Exception):
    """An automatically supplied observation cannot be removed manually."""


@transaction.atomic
def delete_manual_price(*, asset: Asset, kind: str, date: dt.date) -> None:
    """Remove only manual prices after verifying their source under the quote lock."""
    lock_market_data(writing=True)
    price = AssetPrice.objects.select_for_update().get(asset=asset, kind=kind, date=date)
    if price.source != AssetPrice.Source.MANUAL:
        raise AutomaticPriceError
    price.delete()
    _notify(QuoteBatch(prices=(price,), deleted=True))


class AutomaticRateError(Exception):
    """Only manual rates can be deleted from the shared currency history."""


@transaction.atomic
def delete_manual_rate(*, base: str, quote: str, date: dt.date) -> None:
    """Remove only manual rates after verifying their source under the quote lock."""
    lock_market_data(writing=True)
    rate = FxRate.objects.select_for_update().get(base=base, quote=quote, date=date)
    if rate.source != FxRate.Source.MANUAL:
        raise AutomaticRateError
    rate.delete()
    _notify(QuoteBatch(rates=(rate,), deleted=True))
