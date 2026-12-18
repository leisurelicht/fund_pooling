"""Quote corrections must find the right valuations without probing once per close."""

from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase

from market_data.calendar import ONE_DAY
from market_data.models import Asset, AssetPrice, FxRate
from market_data.services.quotes import QuoteBatch
from snapshots.models import DailySnapshot, SnapshotQuoteUse
from snapshots.quote_uses import affected_closes


class QuoteCoverageTests(TestCase):
    """One year of daily USD holdings and another book with a different opening day."""

    def setUp(self) -> None:
        """Keep the valuation day distinct from the snapshot date for the second book."""
        self.asset = Asset.objects.create(code="HISTORY", type="index", currency="USD")
        self.days = [date(2025, 1, 3) + i * ONE_DAY for i in range(370)]
        self.owner = User.objects.create_user("holder", email="holder@example.test")
        self.peer = User.objects.create_user("opener", email="opener@example.test")

        def close(owner: User, day: date) -> DailySnapshot:
            return DailySnapshot(
                user=owner,
                date=day,
                total_market_value=100,
                remaining_cost=100,
                holding_gain=0,
                realized_gain=0,
                in_transit=0,
                net_inflow=0,
            )

        closes = DailySnapshot.objects.bulk_create(
            [close(self.owner, day) for day in self.days] + [close(self.peer, self.days[367])]
        )
        SnapshotQuoteUse.objects.bulk_create(
            [
                SnapshotQuoteUse(
                    snapshot=snap,
                    date=snap.date if snap.user_id == self.owner.pk else self.days[365],
                    asset=self.asset,
                    kind="nav",
                    currency="USD",
                )
                for snap in closes
            ]
        )

    def test_distant_price_and_rate_corrections(self) -> None:
        """Merge Friday and Monday, preserve a long carry, then stop at unchanged quotes."""
        days = self.days
        offsets = [0, 3, 4, 10, 28, 300, 364, 367]
        prices = {
            i: AssetPrice(asset=self.asset, kind="nav", date=days[i], price=11) for i in offsets
        }
        rates = {i: FxRate(base="USD", quote="CNY", date=days[i], rate=7) for i in offsets}
        AssetPrice.objects.bulk_create(prices.values())
        FxRate.objects.bulk_create(rates.values())
        AssetPrice.objects.create(asset=self.asset, kind="close", date=days[1], price=12)
        FxRate.objects.create(base="USD", quote="JPY", date=days[2], rate=150)
        changed = [364, 0, 10, 3, 0]
        expected = {
            self.owner.pk: set(days[:4] + days[10:28] + days[364:367]),
            self.peer.pk: {days[367]},
        }
        for batch in (
            QuoteBatch(prices=tuple(prices[i] for i in changed)),
            QuoteBatch(rates=tuple(rates[i] for i in changed)),
        ):
            with self.subTest(price=bool(batch.prices)):
                with self.assertNumQueries(3) as queries:
                    self.assertEqual(affected_closes(batch), expected)
                self.assertEqual(queries.captured_queries[-1]["sql"].upper().count("SELECT "), 1)

    def test_many_separate_runs_do_not_expand_to_an_or_per_interval(self) -> None:
        """Group alternating days and runs longer than a week, even in reverse order."""
        prices = AssetPrice.objects.bulk_create(
            [AssetPrice(asset=self.asset, kind="nav", date=d, price=10) for d in self.days]
        )
        for length in (1, 8):
            with self.subTest(length=length):
                # Each run ends with an unchanged quote.
                stop = len(prices) // (length + 1) * (length + 1)
                edits = [p for i, p in enumerate(prices[:stop]) if i % (length + 1) < length]
                expected = {self.owner.pk: {p.date for p in edits}}
                if self.days[365] in expected[self.owner.pk]:
                    expected[self.peer.pk] = {self.days[367]}
                batch = QuoteBatch(prices=tuple(reversed(edits)))
                with self.assertNumQueries(3) as queries:
                    self.assertEqual(affected_closes(batch), expected)
                self.assertNotIn(" OR ", queries.captured_queries[-1]["sql"].upper())

    def test_deleted_quote_and_open_ended_run(self) -> None:
        """A deletion has no row to select. The last quote carries to the end of history."""
        friday = AssetPrice(asset=self.asset, kind="nav", date=self.days[0], price=10)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.days[3], price=11)
        with self.assertNumQueries(2):
            affected = affected_closes(QuoteBatch(prices=(friday,), deleted=True))
            self.assertEqual(affected, {self.owner.pk: set(self.days[:3])})

        rates = FxRate.objects.bulk_create(
            [FxRate(base="USD", quote="CNY", date=d, rate=7) for d in self.days[367:369]]
        )
        with self.assertNumQueries(2):
            affected = affected_closes(QuoteBatch(rates=tuple(rates)))
            self.assertEqual(affected, {self.owner.pk: set(self.days[367:])})
