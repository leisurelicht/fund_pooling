"""Regression coverage for the combined asset detail read model through its HTTP route."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from portfolio.models import Asset, AssetPrice, Channel, FxRate, RedemptionReceipt, Transaction


class AssetDetailTests(TestCase):
    """One shared asset, an authenticated investor, and independently dated observations."""

    day = date(2026, 11, 25)

    def setUp(self) -> None:
        """Freeze just after Shanghai midnight and create an empty USD book."""
        self.enterContext(
            patch(
                "portfolio.views.timezone.now",
                return_value=datetime(2026, 11, 24, 16, 1, tzinfo=UTC),
            )
        )
        self.user = User.objects.create_user("detail", email="detail@example.test")
        self.asset = Asset.objects.create(
            code="000001",
            name="测试美元基金",
            type="index",
            manager="管理人",
            risk_level="R3",
            currency="USD",
            market="CN",
            is_listed=True,
            status="suspended",
        )
        self.channel = Channel.objects.create(user=self.user, name="银行", is_archived=True)
        self.client.force_login(self.user)
        self.url = reverse("portfolio:asset-detail", args=[self.asset.code])

    def entry(self, **fields: Any) -> Transaction:
        """Default to a legacy full subscription with original-currency costs."""
        data = dict(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            amount=100,
            shares=10,
            fx_rate=6,
            type="buy",
            status="confirmed",
            venue="otc",
            trade_date=self.day - timedelta(days=365),
        )
        return Transaction.objects.create(**(data | fields))

    def test_public_catalog_and_actual_price_window(self) -> None:
        """Each kind has its own 30 inclusive Shanghai dates regardless of client timezone."""
        for kind in AssetPrice.Kind.values:
            for age in (-1, 0, 29, 30):
                AssetPrice.objects.create(
                    asset=self.asset,
                    kind=kind,
                    date=self.day - timedelta(days=age),
                    price=10,
                    source="manual" if age else "auto",
                )
        with timezone.override("America/New_York"):
            detail = self.client.get(self.url).json()
        catalog = self.client.get(reverse("portfolio:asset-list"), {"q": self.asset.code}).json()
        self.assertEqual({k: detail[k] for k in catalog["results"][0]}, catalog["results"][0])
        self.assertEqual(
            (detail["holdings"], detail["recent_transactions"], detail["annualized_return"]),
            (None, [], None),
        )
        self.assertEqual(set(detail["prices"]), set(AssetPrice.Kind.values))
        for kind in AssetPrice.Kind.values:
            self.assertEqual(
                detail["prices"][kind],
                [
                    {"kind": kind, "date": "2026-11-25", "price": "10.0000", "source": "auto"},
                    {"kind": kind, "date": "2026-10-27", "price": "10.0000", "source": "manual"},
                ],
            )
        self.assertEqual(
            self.client.get(reverse("portfolio:asset-detail", args=["UNKNOWN"])).status_code, 404
        )
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_price_range_returns_selected_observations_ascending_and_inclusively(self) -> None:
        """Range reads expose only the selected saved series and include both end dates."""
        for kind, age, price, source in (
            ("nav", 4, "1.1000", "auto"),
            ("nav", 2, "1.2000", "manual"),
            ("nav", 0, "1.3000", "auto"),
            ("nav", 5, "1.0000", "auto"),
            ("nav", -1, "1.4000", "auto"),
            ("close", 2, "2.2000", "manual"),
            ("iopv", 2, "3.2000", "manual"),
        ):
            AssetPrice.objects.create(
                asset=self.asset,
                kind=kind,
                date=self.day - timedelta(days=age),
                price=price,
                source=source,
            )

        response = self.client.get(
            reverse("portfolio:asset-prices", args=[self.asset.code]),
            {"from": str(self.day - timedelta(days=4)), "to": str(self.day)},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {"date": "2026-11-21", "price": "1.1000", "source": "auto"},
                {"date": "2026-11-23", "price": "1.2000", "source": "manual"},
                {"date": "2026-11-25", "price": "1.3000", "source": "auto"},
            ],
        )
        close = self.client.get(
            reverse("portfolio:asset-prices", args=[self.asset.code]),
            {
                "kind": "close",
                "from": str(self.day - timedelta(days=4)),
                "to": str(self.day),
            },
        )
        self.assertEqual(
            close.json(),
            [{"date": "2026-11-23", "price": "2.2000", "source": "manual"}],
        )

    def test_price_range_validates_required_dates_kind_and_order(self) -> None:
        """Bad selectors and malformed ranges fail as client errors; missing codes remain 404."""
        url = reverse("portfolio:asset-prices", args=[self.asset.code])
        for params in (
            {"to": str(self.day)},
            {"from": str(self.day), "to": "2026-11-2"},
            {"from": str(self.day), "to": str(self.day), "kind": "iopv"},
            {"from": str(self.day), "to": str(self.day - timedelta(days=1))},
        ):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(url, params).status_code, 400)
        self.assertEqual(
            self.client.get(
                reverse("portfolio:asset-prices", args=["UNKNOWN"]),
                {"from": str(self.day), "to": str(self.day)},
            ).status_code,
            404,
        )

    def test_price_range_supports_query_lookup_and_requires_authentication(self) -> None:
        """Unsafe path codes use exact query lookup while retaining the authenticated contract."""
        unusual = Asset.objects.create(code="A/B", name="斜线代码", type="mix")
        price = AssetPrice.objects.create(
            asset=unusual, date=self.day, kind="nav", price=1.2345
        )
        response = self.client.get(
            reverse("portfolio:asset-prices-by-code"),
            {"code": unusual.code, "from": str(self.day), "to": str(self.day)},
        )
        self.assertEqual(
            response.json(),
            [{"date": str(self.day), "price": "1.2345", "source": "auto"}],
        )
        self.assertEqual(price.kind, "nav")
        self.client.logout()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.get(
                reverse("portfolio:asset-prices-by-code"),
                {"code": unusual.code, "from": str(self.day), "to": str(self.day)},
            ).status_code,
            403,
        )

    def test_currency_and_grouped_valuation_and_owner(self) -> None:
        """Separate owner, channel, venue and asset for holdings, recent rows and XIRR."""
        broker = Channel.objects.create(user=self.user, name="券商")
        other = User.objects.create_user("other", email="other@example.test")
        outsider = Channel.objects.create(user=other, name="别人的渠道")
        for channel, venue in ((self.channel, "otc"), (broker, "otc"), (broker, "exchange")):
            self.entry(channel=channel, venue=venue)
        self.entry(channel=outsider)  # Historical row with an inconsistent owner reference.
        self.entry(user=other, channel=outsider, amount=10000)
        self.entry(asset=Asset.objects.create(code="OTHER", name="其他", type="mix"))
        for kind, price in (("close", 14), ("nav", 11), ("iopv", 30)):
            AssetPrice.objects.create(asset=self.asset, date=self.day, kind=kind, price=price)
        self.assertIsNone(self.client.get(self.url).json()["annualized_return"])
        FxRate.objects.create(date=self.day, base="USD", quote="CNY", rate=7)
        detail = self.client.get(self.url).json()
        holdings = {(r["channel_id"], r["venue"]): r for r in detail["holdings"]}
        self.assertEqual(
            set(holdings), {(broker.pk, "exchange"), (broker.pk, "otc"), (self.channel.pk, "otc")}
        )
        for (_, venue), row in holdings.items():
            expected = ("980.00", "140.00") if venue == "exchange" else ("770.00", "110.00")
            self.assertEqual((row["market_value"], row["market_value_original"]), expected)
            self.assertEqual(
                (row["invested_cost"], row["gain_since_open"]),
                (
                    "600.00000000",
                    "380.00000000000000" if venue == "exchange" else "170.00000000000000",
                ),
            )
            self.assertEqual(
                (
                    row["remaining_cost_unrounded"],
                    row["market_value_unrounded"],
                    row["holding_gain_unrounded"],
                ),
                (
                    "600.00000000",
                    "980.00000000000000" if venue == "exchange" else "770.00000000000000",
                    "380.00000000000000" if venue == "exchange" else "170.00000000000000",
                ),
            )
            self.assertEqual(
                (row["remaining_cost"], row["remaining_cost_original"], row["cost_fx_rate"]),
                ("600.00", "100.00", "6.000000"),
            )
            self.assertEqual(
                (row["cost_per_share"], row["holding_days"], row["price_date"]),
                ("10.0000", 365, str(self.day)),
            )
        self.assertEqual(detail["annualized_return"], "40.0000")
        self.assertEqual(len(detail["recent_transactions"]), 3)
        self.client.force_login(other)
        own = self.client.get(self.url).json()
        self.assertEqual(own["prices"], detail["prices"])
        self.assertEqual([r["channel_name"] for r in own["holdings"]], [outsider.name])
        self.assertEqual([r["amount"] for r in own["recent_transactions"]], ["10000.00"])
        self.assertEqual(own["annualized_return"], "-98.7167")

    def test_unrounded_detail_bases_after_partial_redemption_transfer_and_opening_history(
        self,
    ) -> None:
        """Expose exact return bases after a partial sale, fees, paired transfer and history."""
        self.asset.currency = Asset.Currency.CNY
        self.asset.save(update_fields=["currency"])
        broker = Channel.objects.create(user=self.user, name="券商")
        self.entry(
            type=Transaction.Type.OPENING_BALANCE,
            amount=1000,
            shares=100,
            nav=10,
            fx_rate=1,
            realized_gain=200,
            trade_date=self.day - timedelta(days=365),
        )
        self.entry(
            amount=100,
            shares=10,
            nav=10,
            fx_rate=1,
            fee=5,
            trade_date=self.day - timedelta(days=300),
        )
        self.entry(
            type=Transaction.Type.SELL,
            amount=600,
            net_proceeds=540,
            shares=50,
            nav=12,
            fee=60,
            fx_rate=1,
            trade_date=self.day - timedelta(days=30),
            confirm_date=self.day - timedelta(days=30),
        )
        transfer_group = uuid4()
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            type=Transaction.Type.TRANSFER_OUT,
            venue=Transaction.Venue.OTC,
            status=Transaction.Status.CONFIRMED,
            trade_date=self.day - timedelta(days=10),
            amount=0,
            shares=-20,
            fx_rate=1,
            fee=2,
            transfer_group=transfer_group,
        )
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=broker,
            type=Transaction.Type.TRANSFER_IN,
            venue=Transaction.Venue.OTC,
            status=Transaction.Status.CONFIRMED,
            trade_date=self.day - timedelta(days=10),
            amount=200,
            shares=20,
            fx_rate=1,
            fee=0,
            transfer_group=transfer_group,
        )
        AssetPrice.objects.create(asset=self.asset, date=self.day, kind="nav", price=12)

        detail = self.client.get(self.url).json()
        rows = {row["channel_id"]: row for row in detail["holdings"]}
        self.assertEqual(set(rows), {self.channel.pk, broker.pk})
        self.assertEqual(
            (rows[self.channel.pk]["shares"], rows[broker.pk]["shares"]),
            ("40.0000", "20.0000"),
        )
        self.assertEqual(
            (rows[self.channel.pk]["remaining_cost"], rows[broker.pk]["remaining_cost"]),
            ("400.00", "200.00"),
        )
        self.assertEqual(
            (rows[self.channel.pk]["realized_gain"], rows[self.channel.pk]["fee_total"]),
            ("238.00", "67.00"),
        )
        raw_fields = (
            "remaining_cost_unrounded",
            "market_value_unrounded",
            "holding_gain_unrounded",
        )
        self.assertEqual(
            tuple(
                Decimal(rows[channel_id][field])
                for channel_id in (self.channel.pk, broker.pk)
                for field in raw_fields
            ),
            (
                Decimal("400"),
                Decimal("480"),
                Decimal("80"),
                Decimal("200"),
                Decimal("240"),
                Decimal("40"),
            ),
        )
        self.assertEqual(
            (
                Decimal(rows[self.channel.pk]["invested_cost"]),
                Decimal(rows[self.channel.pk]["gain_since_open"]),
                Decimal(rows[broker.pk]["invested_cost"]),
                Decimal(rows[broker.pk]["gain_since_open"]),
            ),
            (
                Decimal("900"),
                Decimal("118"),
                Decimal("200"),
                Decimal("40"),
            ),
        )
        self.assertEqual(
            (rows[self.channel.pk]["cumulative_gain_pct"], rows[broker.pk]["cumulative_gain_pct"]),
            ("13.11", "20.00"),
        )

    def test_detail_unrounded_decimal_values_are_plain_strings(self) -> None:
        """Tiny but legal FX amounts remain fixed-point decimal strings."""
        FxRate.objects.create(date=self.day, base="USD", quote="CNY", rate=Decimal("0.000001"))
        self.entry(
            amount=Decimal("0.01"),
            shares=1,
            nav=Decimal("0.0100"),
            fx_rate=Decimal("0.000001"),
        )
        AssetPrice.objects.create(
            asset=self.asset,
            date=self.day,
            kind="nav",
            price=Decimal("0.0100"),
        )

        row = self.client.get(self.url).json()["holdings"][0]
        self.assertEqual(Decimal(row["remaining_cost_unrounded"]), Decimal("0.00000001"))
        self.assertEqual(Decimal(row["market_value_unrounded"]), Decimal("0.00000001"))
        self.assertEqual(Decimal(row["holding_gain_unrounded"]), Decimal("0"))
        self.assertEqual(Decimal(row["invested_cost"]), Decimal("0.00000001"))
        self.assertEqual(Decimal(row["gain_since_open"]), Decimal("0"))
        for field in (
            "remaining_cost_unrounded",
            "market_value_unrounded",
            "holding_gain_unrounded",
            "invested_cost",
            "gain_since_open",
        ):
            self.assertNotRegex(row[field], r"[eE]")

    def test_expired_nav_keeps_quote_and_close_position(self) -> None:
        """At the Shanghai NAV deadline only the overdue venue loses its usable mark."""
        self.entry()
        self.entry(venue="exchange")
        FxRate.objects.create(date=self.day, base="USD", quote="CNY", rate=7)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=date(2026, 11, 20), price=10)
        AssetPrice.objects.create(asset=self.asset, kind="close", date=self.day, price=12)
        for minute, expected in ((49, "700.00"), (50, None)):
            with patch(
                "portfolio.views.timezone.now",
                return_value=datetime(2026, 11, 25, 15, minute, tzinfo=UTC),
            ):
                detail = self.client.get(self.url).json()
            rows = {h["venue"]: h for h in detail["holdings"]}
            self.assertEqual(
                (rows["otc"]["market_value"], rows["exchange"]["market_value"]),
                (expected, "840.00"),
            )
            self.assertEqual(rows["otc"]["price_date"], "2026-11-20" if expected else None)
            self.assertEqual(detail["annualized_return"], "28.3333" if expected else None)
            self.assertEqual([p["date"] for p in detail["prices"]["nav"]], ["2026-11-20"])

    def test_recent_limit_order_and_legacy_split_receipts(self) -> None:
        """The recent ten use the filtered ledger's tie order and actual fill values."""
        for _ in range(11):
            self.entry()
        self.entry(status="voided", trade_date=self.day)
        tx = self.entry(type="sell", amount=9999, fee=0, shares=8, nav=99, trade_date=self.day)
        for shares, nav, remainder in ((2, 8, "defer"), (6, 10, "complete")):
            RedemptionReceipt.objects.create(
                transaction=tx,
                client_request_id=uuid4(),
                shares=shares,
                nav=nav,
                amount=shares * nav,
                fee=0,
                fx_rate=6,
                confirm_date=self.day,
                remainder=remainder,
            )
        recent = self.client.get(self.url).json()["recent_transactions"]
        listed = self.client.get(
            reverse("portfolio:transaction-create"),
            {"asset_code": self.asset.code, "page_size": "10"},
        ).json()["results"]
        self.assertEqual(len(recent), 10)
        self.assertEqual(recent, [{key: row[key] for key in recent[0]} for row in listed])
        self.assertEqual(
            (recent[0]["id"], recent[0]["amount"], recent[0]["nav"], recent[1]["status"]),
            (tx.pk, "76.00", None, "voided"),
        )

    def test_catalog_codes_at_action_and_encoded_path(self) -> None:
        """Accepted catalog codes remain readable at the sync action and across path segments."""
        for code in ("sync", "A/B", "A\nB", "A/\nB"):
            url = reverse("portfolio:asset-detail", args=[code])
            self.assertEqual(self.client.get(url).status_code, 404)
            created = self.client.post(
                reverse("portfolio:asset-list"),
                {"code": code, "name": "样例", "type": "other"},
                content_type="application/json",
            )
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.json()["code"], code)
            self.assertEqual(self.client.get(url).json()["code"], code)
            self.assertEqual(resolve(f"/assets/{code}").url_name, "spa")

    def test_exact_query_for_dot_codes(self) -> None:
        """Use the same authenticated detail contract without browser path normalization."""
        lookup = reverse("portfolio:asset-detail-by-code")
        self.assertEqual(self.client.get(lookup).status_code, 404)
        for code in (".", "..", "A/B", "sync", "A/../B", "A\nB", "A?#&+%"):
            with self.subTest(code=code):
                self.assertEqual(self.client.get(lookup, {"code": code}).status_code, 404)
                Asset.objects.create(code=code, name=code, type="other")
                result = self.client.get(lookup, {"code": code}).json()
                self.assertEqual(result["code"], code)
                self.assertIsNone(result["holdings"])
        self.client.logout()
        self.assertEqual(self.client.get(lookup, {"code": "."}).status_code, 403)
