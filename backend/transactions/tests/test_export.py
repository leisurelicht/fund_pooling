"""CSV 下载与原始流水的精度、归属和成交结果。"""

import csv
import json
from codecs import BOM_UTF8
from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from market_data.models import Asset
from portfolio.models import RedemptionReceipt, Transaction
from portfolio.tests.helpers.confirmation_book import ConfirmationBook


class ExportTests(ConfirmationBook, TestCase):
    """从下载的附件反解析全部列，按一份申请汇总多张赎回回单。"""

    def setUp(self) -> None:
        """建立独立的交易账本。"""
        self.seed()
        self.export = reverse("portfolio:export-transactions")

    def rows(self, owner: User | None = None) -> list[dict[str, str]]:
        """请求标准 CSV，允许备注中出现双引号、逗号及回车。"""
        response = self.client.get(self.export, HTTP_ACCEPT="text/csv")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/csv"))
        self.assertEqual(response["X-User-Id"], str((owner or self.user).pk))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTrue(response.content.startswith(BOM_UTF8))
        reader = csv.DictReader(StringIO(response.content.decode("utf-8-sig"), newline=""))
        self.assertEqual(
            reader.fieldnames,
            (
                "trade_date asset_code asset_name type venue channel_name amount currency "
                "fx_rate shares nav fee status notes created_at confirmed_amount refund_amount "
                "failed_on net_proceeds"
            ).split(),
        )
        return list(reader)

    def test_download_all_and_only_owner_rows(self) -> None:
        """下载包含撤销、转移两侧及全部分页，不泄露其他用户，并按上海日命名。"""
        self.assertEqual(self.export, "/api/portfolio/export/transactions/")
        now = datetime(2026, 11, 19, 16, tzinfo=UTC)
        with patch("portfolio.views.export.timezone.now", return_value=now):
            self.assertEqual(
                self.client.get(self.export)["Content-Disposition"],
                'attachment; filename="transactions_2026-11-20.csv"',
            )
        other = User.objects.create_user("other", email="other@example.test")
        self.client.force_login(other)
        self.assertEqual(self.rows(other), [])
        self.order(
            "buy",
            amount=10,
            user=other,
            channel=UserChannel.objects.create(user=other, name="私有"),
        )
        self.client.force_login(self.user)
        for i in range(22):
            self.order("buy", amount=100, status="voided", notes=str(i))
        group = uuid4()
        for kind in ("transfer_out", "transfer_in"):
            self.order(kind, amount=10, shares=1, status="confirmed", transfer_group=group)
        rows = self.rows()
        self.assertEqual(len(rows), 25)
        self.assertEqual([r["type"] for r in rows[:2]], ["transfer_in", "transfer_out"])
        self.assertTrue(all(r["channel_name"] == self.bank.name for r in rows))
        self.assertEqual(rows[2]["status"], "voided")
        self.client.logout()
        self.assertEqual(self.client.get(self.export).status_code, 403)

    def test_decimal_precision_and_text(self) -> None:
        """原币不经浮点数，恶意表格公式按文本导出，负份额仍为数值。"""
        asset = Asset.objects.create(code="000012", name="计价,外币", type="qdii", currency="USD")
        notes = '含逗号,双引号"以及\r\n换行'
        tx = self.order(
            "sell",
            asset=asset,
            venue="exchange",
            amount="9999999999999999.99",
            shares="99999999999999.9999",
            fx_rate="7.123456",
            nav="12345678.9012",
            fee="0.01",
            status="confirmed",
            notes=notes,
        )
        row = self.rows()[0]
        self.assertEqual(datetime.fromisoformat(row["created_at"]), tx.created_at)
        self.assertEqual(
            list(row.values()),
            [
                str(self.mon),
                "000012",
                "计价,外币",
                "sell",
                "exchange",
                "本账本",
                "9999999999999999.99",
                "USD",
                "7.123456",
                "99999999999999.9999",
                "12345678.9012",
                "0.01",
                "confirmed",
                notes,
                row["created_at"],
                "",
                "",
                "",
                "",
            ],
        )
        self.order("share_adjustment", amount=0, shares=-1, status="confirmed", notes=" \t=1+1")
        safe = self.rows()[0]
        self.assertEqual((safe["shares"], safe["notes"]), ("-1.0000", "' \t=1+1"))

    def test_subscriptions_and_failures(self) -> None:
        """待确认、部分接受、旧版全额接受、整笔失败和未成交赎回口径。"""
        self.order("buy", amount=500)
        self.order("buy", amount=500, confirmed_amount=300, shares=30, status="confirmed")
        self.order("buy", amount=500, shares=50, status="confirmed")
        self.order("buy", amount=500, confirmed_amount=0, status="failed", failed_on=self.wed)
        self.order(
            "sell", shares=80, amount=0, net_proceeds=0, status="failed", failed_on=self.thu, fee=0
        )
        self.order("sell", shares=80)
        keys = "amount confirmed_amount refund_amount failed_on net_proceeds fee".split()
        rows = list(reversed(self.rows()))
        self.assertEqual(
            [[r[k] for k in keys] for r in rows[1:]],
            [
                ["500.00", "", "", "", "", "0.00"],
                ["500.00", "300.00", "200.00", "", "", "0.00"],
                ["500.00", "500.00", "0.00", "", "", "0.00"],
                ["500.00", "0.00", "500.00", str(self.wed), "", "0.00"],
                ["0.00", "", "", str(self.thu), "0.00", "0.00"],
                ["", "", "", "", "", ""],
            ],
        )
        self.assertEqual((rows[-2]["shares"], rows[-2]["status"]), ("80.0000", "failed"))

    def test_redemption_receipts(self) -> None:
        """有实际成交的延期赎回也汇总，后续回单缺费用时不冒充免收。"""
        sale = self.order("sell", shares=80, amount=999, fee=10, nav=10)
        first = RedemptionReceipt.objects.create(
            transaction=sale,
            result_version=sale.updated_at,
            client_request_id=uuid4(),
            confirm_date=self.tue,
            shares=50,
            nav="8.0001",
            amount="400.01",
            fee=0,
            net_proceeds="400.00",
            fx_rate=1,
            remainder="defer",
        )
        keys = "status shares amount nav fee net_proceeds".split()

        def outcome() -> list[str]:
            row = self.rows()[0]
            return [row[k] for k in keys]

        self.assertEqual(outcome(), ["pending", "80.0000", "400.01", "8.0001", "0.00", "400.00"])
        second = RedemptionReceipt.objects.create(
            transaction=sale,
            result_version=sale.updated_at,
            client_request_id=uuid4(),
            confirm_date=self.thu,
            shares=30,
            nav=9,
            amount=270,
            fee=None,
            net_proceeds="267.96",
            fx_rate=1,
            remainder="complete",
        )
        sale.status = "confirmed"
        sale.save(update_fields=["status"])
        self.assertEqual(outcome(), ["confirmed", "80.0000", "670.01", "", "", "667.96"])
        second.fee = 2
        second.save(update_fields=["fee"])
        first.fee = 1
        first.save(update_fields=["fee"])
        self.assertEqual(outcome(), ["confirmed", "80.0000", "670.01", "", "3.00", "667.96"])

    def usd_sale(self) -> Transaction:
        """申请按 6.5 预填，后续以平台逐笔确认的成交汇率为准。"""
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        self.user.transactions.update(fx_rate="6.500000")
        return self.order("sell", shares=80, fx_rate="6.500000")

    def test_partial_cancel_uses_receipt_rate(self) -> None:
        """只有一张部分成交回单，原份额保留、净款和汇率取本次实收。"""
        sale = self.usd_sale()
        data = self.partial(sale, fx_rate="7.123456", remainder_action="cancel")
        self.assertEqual(self.post(sale, **data).status_code, 200)
        row = self.rows()[0]
        self.assertEqual((row["shares"], row["net_proceeds"]), ("80.0000", "395.00"))
        self.assertEqual(row["fx_rate"], "7.123456")
        self.assertEqual(
            Decimal(row["net_proceeds"]) * Decimal(row["fx_rate"]), -self.holdings(self.wed)[2]
        )

    def test_split_redemption_exports_each_rate_with_its_proceeds(self) -> None:
        """延期中与全部成交后均用回单。多汇率可按原精度还原现金流，仍是一行。"""
        sale = self.usd_sale()
        initial = self.post(sale, **self.partial(sale, fx_rate="7.123456")).json()
        self.assertEqual(self.rows()[0]["fx_rate"], "7.123456")
        final = self.post(
            sale,
            confirm_date=str(self.fri),
            version=initial["version"],
            client_request_id=str(uuid4()),
            net_proceeds="329",
            nav=11,
            fx_rate="7.250001",
        )
        self.assertEqual(final.status_code, 200)
        sale_row, opening = self.rows()
        self.assertEqual(opening["fx_rate"], "6.500000")
        self.assertEqual(
            (sale_row["amount"], sale_row["fee"], sale_row["net_proceeds"]),
            ("730.01", "", "724.00"),
        )
        receipts = json.loads(sale_row["fx_rate"])
        self.assertEqual(
            receipts,
            [
                {
                    "confirm_date": str(self.wed),
                    "amount": "400.01",
                    "fee": "5.00",
                    "net_proceeds": "395.00",
                    "fx_rate": "7.123456",
                },
                {
                    "confirm_date": str(self.fri),
                    "amount": "330.00",
                    "fee": None,
                    "net_proceeds": "329.00",
                    "fx_rate": "7.250001",
                },
            ],
        )
        for fill, day in zip(receipts, [self.wed, self.fri], strict=True):
            self.assertEqual(
                Decimal(fill["net_proceeds"]) * Decimal(fill["fx_rate"]), -self.holdings(day)[2]
            )
        sale.receipts.update(fx_rate="7.123456")
        self.assertEqual(self.rows()[0]["fx_rate"], "7.123456")
