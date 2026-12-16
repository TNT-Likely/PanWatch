"""Fetch and snapshot cross-currency rates for portfolio valuation."""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from threading import Lock
from typing import Literal
from zoneinfo import ZoneInfo

import httpx

CashCurrency = Literal["CNY", "HKD", "USD"]
SUPPORTED_BASE_CURRENCIES = ("CNY", "HKD", "USD")
_CNY_TICKERS = {"HKD": "fx_shkdcny", "USD": "fx_susdcny"}
_CACHE_TTL = timedelta(hours=1)
_MAX_SOURCE_AGE = timedelta(days=4)


def decimal_amount(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


@dataclass(frozen=True)
class FxQuote:
    rate: Decimal
    observed_at: datetime
    source_timestamp: datetime | None = None
    source: str = "sina"

    def usable(self, now: datetime) -> bool:
        if self.observed_at + _CACHE_TTL < now:
            return False
        return self.source_timestamp is None or (
            now - _MAX_SOURCE_AGE <= self.source_timestamp <= now + timedelta(minutes=5)
        )


def _fetch_sina_quote(ticker: str, now: datetime) -> FxQuote | None:
    response = httpx.get(
        f"https://hq.sinajs.cn/list={ticker}",
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"},
        timeout=5,
    )
    response.raise_for_status()
    raw = response.text.partition('"')[2].partition('"')[0]
    fields = raw.split(",")
    rate = decimal_amount(fields[1]) if len(fields) > 1 else None
    if rate is None or rate <= 0:
        return None
    source_timestamp = None
    for field in fields[2:]:
        if len(field) != 10 or field[4] != "-" or field[7] != "-":
            continue
        try:
            source_timestamp = datetime.fromisoformat(f"{field}T{fields[0]}").replace(
                tzinfo=ZoneInfo("Asia/Shanghai")
            ).astimezone(UTC)
        except ValueError:
            continue
        break
    return FxQuote(rate, now, source_timestamp)


@dataclass(frozen=True)
class FxRate:
    source_currency: str
    target_currency: str
    rate: Decimal | None
    status: str
    path: tuple[str, ...]
    source: str | None = None
    observed_at: datetime | None = None
    source_timestamp: datetime | None = None

    def as_dict(self) -> dict:
        return {
            "from": self.source_currency, "to": self.target_currency,
            "rate": str(self.rate) if self.rate is not None else None,
            "status": self.status, "path": list(self.path), "source": self.source,
            "observed_at": self.observed_at, "source_timestamp": self.source_timestamp,
        }


@dataclass(frozen=True)
class FxSnapshot:
    target: str
    rates: tuple[FxRate, ...]

    def rate(self, currency: str | None) -> Decimal | None:
        if currency == self.target:
            return Decimal(1)
        return next((row.rate for row in self.rates if row.source_currency == currency), None)

    def as_dict(self) -> dict:
        observations = [row.observed_at for row in self.rates if row.observed_at]
        return {
            "id": sha256(repr((self.target, self.rates)).encode()).hexdigest(),
            "observed_at": min(observations, default=None),
            "rates": [row.as_dict() for row in self.rates],
        }


class FxService:
    def __init__(self, fetch=_fetch_sina_quote, clock=lambda: datetime.now(UTC)) -> None:
        self._fetch = fetch
        self._clock = clock
        self._quotes: dict[str, FxQuote] = {}
        self._last_attempt: dict[str, datetime] = {}
        self._locks = {currency: Lock() for currency in _CNY_TICKERS}

    def _quote(self, currency: str, refresh: bool) -> FxQuote | None:
        if currency not in _CNY_TICKERS or not refresh:
            return self._quotes.get(currency)
        with self._locks[currency]:
            now = self._clock()
            last = self._last_attempt.get(currency)
            if last is None or now - last >= _CACHE_TTL:
                self._last_attempt[currency] = now
                try:
                    fresh = self._fetch(_CNY_TICKERS[currency], now)
                except (httpx.HTTPError, ValueError):
                    fresh = None
                if fresh is not None and fresh.rate.is_finite() and fresh.rate > 0:
                    self._quotes[currency] = fresh
            return self._quotes.get(currency)

    def snapshot(self, currencies, target: str, *, refresh: bool = True) -> FxSnapshot:
        sources = sorted(set(currencies) - {None})
        legs = {currency for source in sources if source != target
                for currency in (source, target) if currency != "CNY"}
        quotes = {currency: self._quote(currency, refresh) for currency in sorted(legs)}
        now = self._clock()
        rates = []
        for source in sources:
            if source == target:
                rates.append(FxRate(source, target, Decimal(1), "available", (source,), "identity"))
                continue
            inputs = [quotes[currency] for currency in (source, target) if currency != "CNY"]
            path = (source, target) if "CNY" in (source, target) else (source, "CNY", target)
            if any(quote is None for quote in inputs):
                rates.append(FxRate(source, target, None, "missing", path))
                continue
            observed_at = min(quote.observed_at for quote in inputs)
            source_timestamp = (
                min(quote.source_timestamp for quote in inputs)
                if all(quote.source_timestamp for quote in inputs) else None
            )
            provider = "+".join(sorted({quote.source for quote in inputs}))
            available = all(quote.usable(now) for quote in inputs)
            source_rate = Decimal(1) if source == "CNY" else quotes[source].rate
            target_rate = Decimal(1) if target == "CNY" else quotes[target].rate
            rates.append(FxRate(source, target, source_rate / target_rate if available else None,
                                "available" if available else "stale", path, provider,
                                observed_at, source_timestamp))
        return FxSnapshot(target, tuple(rates))


fx_service = FxService()
