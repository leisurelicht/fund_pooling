"""Regression coverage for the combined asset detail read model through its HTTP route."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice, FxRate
from portfolio.models import RedemptionReceipt, Transaction


class AssetDetailTests(TestCase):
    """One shared asset, an authenticated investor, and independently dated observations."""

    day = date(2026, 11, 25)

    def setUp(self) -> None:
        """Freeze just after Shanghai midnight and create an empty USD book."""
        self.enterContext(
            patch(
                "portfolio.views.assets.timezone.now",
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
        self.channel = UserChannel.objects.create(user=self.user, name="银行", is_archived=True)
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
        catalog = self.client.get(reverse("market_data:asset-list"), {"q": self.asset.code}).json()
        self.assertEqual({k: detail[k] for k in catalog["results"][0]}, catalog["results"][0])
        self.assertEqual(
            (detail["holdings"], detail["recent_transactions"], detail["annualized_return"]),
            (None, [], None),
        )
        self.assertIsNone(detail["totals"])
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

    def test_currency_and_grouped_valuation_and_owner(self) -> None:
        """Separate owner, channel, venue and asset for holdings, recent rows and XIRR."""
        broker = UserChannel.objects.create(user=self.user, name="券商")
        other = User.objects.create_user("other", email="other@example.test")
        outsider = UserChannel.objects.create(user=other, name="别人的渠道")
        for channel, venue in ((self.channel, "otc"), (broker, "otc"), (broker, "exchange")):
            self.entry(channel=channel, venue=venue)
        self.entry(channel=outsider)  # Historical row with an inconsistent owner reference.
        self.entry(user=other, channel=outsider, amount=10000)
        self.entry(asset=Asset.objects.create(code="OTHER", name="其他", type="mix"))
        for kind, price in (("close", 14), ("nav", 11), ("iopv", 30)):
            AssetPrice.objects.create(asset=self.asset, date=self.day, kind=kind, price=price)
        missing = self.client.get(self.url).json()
        self.assertIsNone(missing["annualized_return"])
        self.assertEqual(missing["totals"]["missing_fx"], 3)
        for field in ("market_value", "holding_gain", "total_gain", "cumulative_gain_pct"):
            self.assertIsNone(missing["totals"][field])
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
                (row["remaining_cost"], row["remaining_cost_original"], row["cost_fx_rate"]),
                ("600.00", "100.00", "6.000000"),
            )
            self.assertEqual(
                (row["cost_per_share"], row["holding_days"], row["price_date"]),
                ("10.0000", 365, str(self.day)),
            )
        self.assertEqual(detail["annualized_return"], "40.0000")
        self.assertEqual(detail["totals"]["market_value"], "2520.00")
        self.assertEqual(detail["totals"]["cumulative_gain_pct"], "40.00")
        self.assertEqual(len(detail["recent_transactions"]), 3)
        self.client.force_login(other)
        own = self.client.get(self.url).json()
        self.assertEqual(own["prices"], detail["prices"])
        self.assertEqual([r["channel_name"] for r in own["holdings"]], [outsider.name])
        self.assertEqual([r["amount"] for r in own["recent_transactions"]], ["10000.00"])
        self.assertEqual(own["annualized_return"], "-98.7167")
        self.assertEqual(own["totals"]["market_value"], "770.00")

    def test_totals_round_once_and_use_unrounded_percentage(self) -> None:
        """Two channels at 1.0040 CNY agree with the unrounded portfolio calculation."""
        self.asset.currency = "CNY"
        self.asset.save()
        for channel in (self.channel, UserChannel.objects.create(user=self.user, name="直销")):
            self.entry(channel=channel, amount=1, shares=1, fx_rate=1)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.day, price="1.0040")
        detail = self.client.get(self.url).json()
        self.assertEqual([row["market_value"] for row in detail["holdings"]], ["1.00", "1.00"])
        self.assertEqual(
            detail["totals"],
            {
                "shares": "2.0000",
                "remaining_cost": "2.00",
                "market_value": "2.01",
                "holding_gain": "0.01",
                "holding_gain_pct": "0.40",
                "total_gain": "0.01",
                "cumulative_gain_pct": "0.40",
                "missing_price": 0,
                "missing_fx": 0,
            },
        )

    def test_cumulative_gains_include_history_and_closed_channels(self) -> None:
        """Only returns since opening enter the ratio, even after another channel exits."""
        self.asset.currency = "CNY"
        self.asset.save()
        self.entry(type="opening_balance", amount=1000, shares=100, fx_rate=1, realized_gain=200)
        self.entry(type="cash_dividend", amount=50, shares=0, fx_rate=1, trade_date=self.day)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.day, price=10)
        totals = self.client.get(self.url).json()["totals"]
        self.assertEqual((totals["total_gain"], totals["cumulative_gain_pct"]), ("250.00", "5.00"))
        closed = UserChannel.objects.create(user=self.user, name="已清仓")
        self.entry(channel=closed, amount=500, shares=50, fx_rate=1)
        self.entry(
            channel=closed,
            type="sell",
            amount=650,
            shares=50,
            fee=0,
            fx_rate=1,
            trade_date=self.day,
        )
        detail = self.client.get(self.url).json()
        self.assertEqual(len(detail["holdings"]), 1)
        self.assertEqual(detail["totals"]["total_gain"], "400.00")
        self.assertEqual(detail["totals"]["cumulative_gain_pct"], "13.33")
        self.assertEqual(detail["holdings"][0]["cumulative_gain_pct"], "5.00")

    def test_expired_nav_keeps_quote_and_close_position(self) -> None:
        """At the Shanghai NAV deadline only the overdue venue loses its usable mark."""
        self.entry()
        self.entry(venue="exchange")
        FxRate.objects.create(date=self.day, base="USD", quote="CNY", rate=7)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=date(2026, 11, 20), price=10)
        AssetPrice.objects.create(asset=self.asset, kind="close", date=self.day, price=12)
        for minute, expected in ((49, "700.00"), (50, None)):
            with patch(
                "portfolio.views.assets.timezone.now",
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
            totals = detail["totals"]
            self.assertEqual(totals["missing_price"], 0 if expected else 1)
            self.assertEqual(totals["market_value"], "1540.00" if expected else "840.00")
            self.assertEqual(totals["total_gain"], "340.00" if expected else None)
            self.assertEqual(totals["cumulative_gain_pct"], "28.33" if expected else None)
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
                result_version=tx.updated_at,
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

    def test_recent_partial_results_from_archived_channel(self) -> None:
        """Keep the original application alongside the confirmed, deferred and cancelled units."""
        self.entry(confirmed_amount=80, shares=8, nav=10)
        for status, remainder in (("pending", "defer"), ("confirmed", "cancel")):
            order = self.entry(
                type="sell", status=status, trade_date=self.day, shares=4, amount=40, fee=5
            )
            RedemptionReceipt.objects.create(
                transaction=order,
                result_version=order.updated_at,
                client_request_id=uuid4(),
                shares=2,
                nav=9,
                amount=18,
                fee="0.25",
                fx_rate=6,
                confirm_date=self.day,
                remainder=remainder,
            )
        ended, deferred, buy = self.client.get(self.url).json()["recent_transactions"]
        self.assertEqual((buy["confirmed_amount"], buy["refund_amount"]), ("80.00", "20.00"))
        for row in (ended, deferred):
            self.assertEqual(row["channel_name"], self.channel.name)
            self.assertEqual((row["shares"], row["confirmed_shares"]), ("4.0000", "2.0000"))
            self.assertEqual(
                (row["amount"], row["fee"], row["net_proceeds"]), ("18.00", "0.25", "17.75")
            )
        self.assertEqual((ended["status"], ended["cancelled_shares"]), ("confirmed", "2.0000"))
        self.assertEqual((deferred["status"], deferred["remaining_shares"]), ("pending", "2.0000"))

    def test_catalog_codes_at_action_and_encoded_path(self) -> None:
        """Accepted catalog codes remain readable at the sync action and across path segments."""
        for code in ("sync", "A/B", "A\nB", "A/\nB"):
            url = reverse("portfolio:asset-detail", args=[code])
            self.assertEqual(self.client.get(url).status_code, 404)
            created = self.client.post(
                reverse("market_data:asset-list"),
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
