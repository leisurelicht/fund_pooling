"""Shared quote transaction and admin write boundaries."""

from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.tests.clients import open_page
from market_data.models import Asset, AssetPrice, FxRate
from market_data.services.quotes import QuoteBatch, quotes_changed, store_quotes


class QuoteWriteTests(TestCase):
    """Quote ingestion is atomic with all dependent work."""

    def setUp(self) -> None:
        """Prepare an existing price and an as-yet missing foreign exchange rate."""
        day = date(2026, 1, 5)
        asset = Asset.objects.create(code="QUOTE", name="历史", type="index")
        self.price = AssetPrice.objects.create(asset=asset, date=day, kind="nav", price=1)
        self.rate = FxRate(base="USD", quote="CNY", date=day, rate=7)

    def test_mixed_batch_rolls_back_with_consumer(self) -> None:
        """A consumer can inspect written observations and abort the entire mixed batch."""

        def reject(*, batch: QuoteBatch, **_kwargs: object) -> None:
            self.assertEqual(AssetPrice.objects.get().price, 2)
            self.assertEqual(FxRate.objects.get().rate, 7)
            self.assertEqual(batch.prices, (manual,))
            self.assertEqual(batch.rates, (self.rate,))
            raise ArithmeticError("消费者回填失败")

        manual = AssetPrice(
            asset=self.price.asset, date=self.price.date, kind="nav", price=2, source="manual"
        )
        quotes_changed.connect(reject, sender=QuoteBatch)
        self.addCleanup(quotes_changed.disconnect, reject, sender=QuoteBatch)
        with self.assertRaisesMessage(ArithmeticError, "消费者回填失败"):
            store_quotes(prices=[manual], rates=[self.rate])
        self.price.refresh_from_db()
        self.assertEqual((self.price.price, self.price.source), (1, "auto"))
        self.assertFalse(FxRate.objects.exists())

    def test_admin_cannot_bypass_quote_service(self) -> None:
        """Even a superuser can inspect quotes but must use the regular APIs to change them."""
        open_page(self.client, User.objects.create_superuser("auditor", email="a@example.test"))
        self.rate.save()
        for quote in (self.price, self.rate):
            with self.subTest(quote=quote):
                prefix = f"admin:market_data_{quote._meta.model_name}"
                change = reverse(f"{prefix}_change", args=[quote.pk])
                self.assertEqual(self.client.get(change).status_code, 200)
                self.assertEqual(self.client.post(change).status_code, 403)
                self.assertEqual(self.client.get(reverse(f"{prefix}_add")).status_code, 403)
                delete = reverse(f"{prefix}_delete", args=[quote.pk])
                self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
                quote.refresh_from_db()
