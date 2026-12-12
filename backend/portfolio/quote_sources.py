"""Public fund series used by AKShare and ECB daily euro reference rates."""

import csv
import json
import re
import ssl
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException
from http.client import HTTPException
from io import StringIO
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import certifi

from portfolio.domain import SATURDAY, easter_sunday
from portfolio.domain.valuation import SHANGHAI
from portfolio.models import Asset, AssetPrice

NAV_PROVIDER = "eastmoney_unit_nav"
CLOSE_PROVIDER = "tencent_unadjusted_close"
FX_PROVIDER = "ecb_euro_reference"
FRANKFURT = ZoneInfo("Europe/Berlin")
MAX_RESPONSE = 16 * 1024 * 1024
ONE_DAY = timedelta(days=1)
ECB_PUBLICATION_HOUR = 16


class QuoteSourceError(ValueError):
    """The remote series cannot be identified, downloaded or decoded."""


def _read(url: str) -> str:
    """Fetch public series; never forward account credentials or a user's request headers."""
    request = Request(url, headers={"User-Agent": "fund-pooling/0.1"})
    try:
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=certifi.where())
        with urlopen(request, timeout=8, context=context) as response:
            data = response.read(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE:
            raise QuoteSourceError("行情响应过大")
        return data.decode("utf-8-sig")
    except (OSError, HTTPException, UnicodeError) as exc:
        raise QuoteSourceError(f"行情源读取失败（{type(exc).__name__}）") from exc


def _price(raw: object) -> Decimal | None:
    try:
        value = Decimal(str(raw))
        if value.is_finite() and 0 < value < 10**8 and value == value.quantize(Decimal(".0001")):
            return value
    except DecimalException:
        pass
    return None


def _js_value(script: str, name: str) -> object:
    match = re.search(rf"\bvar\s+{name}\s*=\s*", script)
    if match is None:
        raise QuoteSourceError("基金行情缺少序列或身份字段")
    # Decode the JSON literal only. The source also contains executable JavaScript.
    return json.JSONDecoder(parse_float=Decimal).raw_decode(script, match.end())[0]


def _nav(asset: Asset, days: set[date]) -> dict[date, Decimal]:
    script = _read(f"https://fund.eastmoney.com/pingzhongdata/{asset.code}.js")
    if _js_value(script, "fS_code") != asset.code:
        raise QuoteSourceError("净值代码与请求不符")
    profile = _read(f"https://fund.eastmoney.com/{asset.code}.html")
    if _js_value(profile, "fundCodeStr") != asset.code:
        raise QuoteSourceError("基金资料页代码与净值代码不符")
    # The fund detail page explicitly declares the currency of this share class.
    # Short names can abbreviate 美元现汇 to 美元汇, or refer to underlying USD bonds.
    denomination = _js_value(profile, "currency")
    currencies = {"元": "CNY", "人民币": "CNY", "美元": "USD"}
    if not isinstance(denomination, str) or denomination not in currencies:
        raise QuoteSourceError("基金源未提供可识别的份额币种")
    if asset.currency != currencies[denomination]:
        raise QuoteSourceError("基金份额币种与资产不符")
    rows = _js_value(script, "Data_netWorthTrend")
    if not isinstance(rows, list):
        raise QuoteSourceError("缺少单位净值序列")
    result = {}
    for row in rows:
        day = datetime.fromtimestamp(row["x"] // 1000, SHANGHAI).date()
        if day in days and (value := _price(row["y"])) is not None:
            result[day] = value
    return result


def _close(asset: Asset, days: set[date]) -> dict[date, Decimal]:
    if asset.currency != "CNY" or not asset.code.startswith(("1", "5")):
        raise QuoteSourceError("场内行情源只提供沪深人民币基金")
    market = "sh" if asset.code.startswith("5") else "sz"
    symbol = market + asset.code
    result = {}
    # Tencent limits the number of daily bars per response. A calendar year fits
    # in 366 observations; a sparse old dependency never consumes a recent year's quota.
    for year in sorted({day.year for day in days}):
        params = urlencode({"param": f"{symbol},day,{year}-01-01,{year}-12-31,366,"})
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?{params}"
        payload = json.loads(_read(url))
        series = payload["data"][symbol]
        if payload["code"] != 0 or series["qt"][symbol][2] != asset.code:
            raise QuoteSourceError("不复权日线的市场或代码与请求不符")
        # Only 'day' is unadjusted. qfqday/hfqday have different economics.
        for row in series["day"]:
            day = date.fromisoformat(row[0])
            if day in days and (value := _price(row[2])) is not None:
                result[day] = value
    return result


def fund_prices(asset: Asset, kind: str, days: set[date]) -> dict[date, Decimal]:
    """Return source-date, original-currency marks for the requested disclosure days."""
    if not re.fullmatch(r"[0-9]{6}", asset.code):
        raise QuoteSourceError("基金源需要六位公开基金代码")
    try:
        if kind == AssetPrice.Kind.NAV:
            return _nav(asset, days)
        if kind == AssetPrice.Kind.CLOSE:
            return _close(asset, days)
        raise QuoteSourceError("不支持的价格类型")
    except QuoteSourceError:
        raise
    except (ValueError, TypeError, IndexError, KeyError, OverflowError, AttributeError) as exc:
        raise QuoteSourceError("基金源返回的行情格式无效") from exc


def ecb_reference_day(day: date) -> date:
    """Latest TARGET publication day on or before the specified calendar date."""
    while True:
        easter = easter_sunday(day.year)
        if (
            day.weekday() < SATURDAY
            and (day.month, day.day) not in {(1, 1), (5, 1), (12, 25), (12, 26)}
            and day not in {easter - 2 * ONE_DAY, easter + ONE_DAY}
        ):
            return day
        day -= ONE_DAY


def latest_ecb_day(as_of: datetime) -> date:
    """Do not require today's rate before the regular 16:00 Frankfurt publication."""
    local = as_of.astimezone(FRANKFURT)
    day = local.date() if local.hour >= ECB_PUBLICATION_HOUR else local.date() - ONE_DAY
    return ecb_reference_day(day)


def usd_cny_rates(days: set[date]) -> dict[date, Decimal]:
    """Derive CNY per USD only from two EUR spot observations on the same source day."""
    params = urlencode(
        {
            "startPeriod": f"{min(days).year}-01-01",
            "endPeriod": f"{max(days).year}-12-31",
            "format": "csvdata",
        }
    )
    url = f"https://data-api.ecb.europa.eu/service/data/EXR/D.USD+CNY.EUR.SP00.A?{params}"
    legs: dict[date, dict[str, Decimal]] = {}
    try:
        for row in csv.DictReader(StringIO(_read(url))):
            currency = row["CURRENCY"]
            if currency not in {"USD", "CNY"} or row["KEY"] != f"EXR.D.{currency}.EUR.SP00.A":
                continue
            day = date.fromisoformat(row["TIME_PERIOD"])
            if day in days and row["OBS_VALUE"]:
                value = Decimal(row["OBS_VALUE"])
                if value.is_finite() and value > 0:
                    legs.setdefault(day, {})[currency] = value
        rates = {
            day: (pair["CNY"] / pair["USD"]).quantize(Decimal(".000001"))
            for day, pair in legs.items()
            if pair.keys() == {"CNY", "USD"}
        }
        return {day: rate for day, rate in rates.items() if 0 < rate < 10**12}
    except QuoteSourceError:
        raise
    except (csv.Error, KeyError, TypeError, DecimalException, ValueError) as exc:
        raise QuoteSourceError("欧洲央行返回的参考汇率格式无效") from exc
