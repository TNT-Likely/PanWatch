"""Value native cash and securities using one immutable FX snapshot."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_HALF_UP, localcontext
import logging
from math import isfinite

from src.modules.portfolio.repository import position_query
from src.platform.marketdata.fx_service import FxSnapshot, decimal_amount, fx_service
from src.platform.marketdata.marketdata_client import md_quote_rows
from src.platform.marketdata.quote_display import daily_quote_fields
from src.platform.markets.registry import get_market
from src.platform.persistence.models import Account, Position, Stock

logger = logging.getLogger(__name__)
_CENT = Decimal("0.01")
_ZERO = Decimal(0)
_METRICS = ("market_value", "cost", "unrealized_pnl", "daily_pnl", "cash", "assets")


def amount(value: Decimal | None) -> float | None:
    if value is None:
        return None
    with localcontext() as context:
        context.prec = max(context.prec, value.adjusted() + 4)
        rounded = float(value.quantize(_CENT, rounding=ROUND_HALF_UP))
    return rounded if isfinite(rounded) else None


def stock_currency(stock, quote=None) -> str | None:
    supplied = (quote or {}).get("currency")
    if isinstance(supplied, str) and len(supplied) == 3 and supplied.isalpha() and supplied.isupper():
        return supplied
    definition = get_market(stock.market)
    return definition.currency if definition is not None else None


def _convert(value: Decimal | None, rate: Decimal | None) -> Decimal | None:
    return value * rate if value is not None and rate is not None else None


def _percent(numerator: Decimal | None, denominator: Decimal | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return amount(numerator * 100 / denominator)


class Values:
    def __init__(self) -> None:
        self.known = defaultdict(Decimal)
        self.count = defaultdict(int)
        self.missing: dict[str, list[dict]] = defaultdict(list)

    def add(self, metric, value, missing) -> None:
        if value is None:
            self.missing[metric].append(missing)
        else:
            self.known[metric] += value
            self.count[metric] += 1

    def extend(self, other: "Values") -> None:
        for metric in _METRICS:
            self.known[metric] += other.known[metric]
            self.count[metric] += other.count[metric]
            self.missing[metric].extend(other.missing[metric])

    def as_dict(self) -> dict:
        result = {}
        for metric in _METRICS:
            known = amount(self.known[metric])
            missing = self.missing[metric]
            if known is None:
                result[metric] = {"value": None, "known_value": None, "coverage": "unavailable",
                                  "missing": [*missing, {"reason": "amount_overflow"}]}
                continue
            result[metric] = (
                {"value": None, "known_value": known, "coverage": "partial" if self.count[metric] else "unavailable",
                 "missing": missing}
                if missing else {"value": known, "coverage": "complete"}
            )
        result["unrealized_pnl_pct"] = (
            _percent(self.known["unrealized_pnl"], self.known["cost"])
            if not self.missing["unrealized_pnl"] and not self.missing["cost"] else None
        )
        return result


def _position_value(position, stock, quote, fx: FxSnapshot, totals: Values, *, include_quotes: bool) -> dict:
    currency = stock_currency(stock, quote)
    rate = fx.rate(currency)
    qty = decimal_amount(position.quantity)
    price = decimal_amount((quote or {}).get("current_price"))
    prev_close = decimal_amount((quote or {}).get("prev_close"))
    cost = decimal_amount(position.cost_price)
    daily = daily_quote_fields(stock.market, quote)
    move_status = daily["daily_move_status"]
    native_value = _convert(price, qty)
    value = _convert(native_value, rate)
    cost_base = _convert(_convert(cost, qty), rate)
    pnl = value - cost_base if value is not None and cost_base is not None else None
    daily_pnl = daily_pct = None
    if include_quotes and move_status in {"closed", "pre_market"}:
        daily_pnl = _ZERO
    elif move_status == "current" and price is not None and prev_close is not None and prev_close > 0:
        daily_pnl = _convert(_convert(price - prev_close, qty), rate)
        daily_pct = _percent(price - prev_close, prev_close)

    for metric, contribution in (
        ("market_value", value), ("assets", value), ("cost", cost_base),
        ("unrealized_pnl", pnl), ("daily_pnl", daily_pnl),
    ):
        missing = {"position_id": position.id, "reason": "quote_pending" if not include_quotes else "quote_missing"}
        if rate is None:
            missing.update(reason="fx_missing", **{"from": currency, "to": fx.target})
        elif metric in {"cost", "unrealized_pnl"} and cost is None:
            missing["reason"] = "cost_missing"
        totals.add(metric, contribution, missing)

    return {
        "id": position.id, "stock_id": stock.id, "symbol": stock.symbol, "name": stock.name,
        "market": stock.market, "asset_type": stock.asset_type, "currency": currency,
        "quantity": position.quantity, "cost_price": position.cost_price,
        "sort_order": position.sort_order or 0, "trading_style": position.trading_style,
        "invested_amount": position.invested_amount, "current_price": float(price) if price is not None else None,
        "prev_close": float(prev_close) if prev_close is not None else None,
        "current_price_base": amount(_convert(price, rate)), "market_value": amount(native_value),
        "market_value_base": amount(value), "cost_base": amount(cost_base), "pnl_base": amount(pnl),
        "pnl_pct": _percent(pnl, cost_base), "daily_pnl_base": amount(daily_pnl), "daily_pnl_pct": daily_pct,
        "exchange_rate": float(rate) if rate is not None else None, **daily,
    }


def value_accounts(accounts, holdings, quotes, fx: FxSnapshot, *, include_quotes: bool) -> dict:
    all_totals = Values()
    by_account = defaultdict(list)
    for position, stock in holdings:
        by_account[position.account_id].append((position, stock))

    account_summaries = []
    for account in accounts:
        totals = Values()
        cash = decimal_amount(account.available_funds if account.available_funds is not None else 0)
        currency = account.cash_currency
        converted = _ZERO if cash == 0 else _convert(cash, fx.rate(currency))
        missing = {"account_id": account.id, "reason": "fx_missing", "from": currency, "to": fx.target}
        totals.add("cash", converted, missing)
        totals.add("assets", converted, missing)
        positions = [
            _position_value(position, stock, quotes.get((stock.market, stock.symbol)), fx, totals,
                            include_quotes=include_quotes)
            for position, stock in by_account[account.id]
        ]
        all_totals.extend(totals)
        account_summaries.append({
            "id": account.id, "name": account.name,
            "cash": {"currency": currency, "amount": float(cash) if cash is not None else None,
                     "amount_base": amount(converted)},
            "total": totals.as_dict(), "positions": positions,
        })
    return {"accounts": account_summaries, "total": all_totals.as_dict()}


def fetch_quotes(stocks, *, fetch=md_quote_rows) -> dict[tuple[str, str], dict]:
    batches = defaultdict(list)
    for stock in stocks:
        batches[stock.market].append(stock.symbol)
    if not batches:
        return {}

    def fetch_batch(batch):
        market, symbols = batch
        try:
            return fetch(symbols, market)
        except Exception:
            logger.exception("Portfolio quotes failed for %s", market)
            return []

    if len(batches) == 1:
        results = [fetch_batch(next(iter(batches.items())))]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(batches))) as pool:
            results = list(pool.map(fetch_batch, batches.items()))
    return {(market, row["symbol"]): row for market, rows in zip(batches, results, strict=True) for row in rows}


def account_holdings(db, scope, account_id=None):
    accounts = db.query(Account).filter(Account.enabled.is_(True))
    if account_id is not None:
        accounts = accounts.filter(Account.id == account_id)
    holdings = position_query(db, account_id).filter(Stock.market.in_(scope.enabled_ids)).order_by(
        Position.account_id, Position.sort_order, Position.id,
    )
    return accounts.order_by(Account.id).all(), holdings.all()


def value_portfolio(db, scope, *, target, account_id=None, include_quotes=True, refresh_fx=True, quote_loader=fetch_quotes):
    accounts, holdings = account_holdings(db, scope, account_id)
    stocks = {stock.id: stock for _, stock in holdings}
    quotes = quote_loader(list(stocks.values())) if include_quotes else {}
    currencies = {stock_currency(stock, quotes.get((stock.market, stock.symbol))) for stock in stocks.values()}
    currencies.update(account.cash_currency for account in accounts if account.available_funds)
    fx = fx_service.snapshot(currencies, target, refresh=refresh_fx)
    return value_accounts(accounts, holdings, quotes, fx, include_quotes=include_quotes), fx, quotes


def diagnostic_holdings(summary):
    """Flatten a complete valuation for consumers of the portfolio diagnostics."""
    if summary["total"]["unrealized_pnl"]["coverage"] != "complete":
        return None
    holdings = {}
    for account in summary["accounts"]:
        for row in account["positions"]:
            key = row["market"], row["symbol"]
            holding = holdings.setdefault(key, {
                "symbol": row["symbol"], "market": row["market"], "name": row["name"],
                "quantity": 0.0, "fx": row["exchange_rate"], "market_value": 0.0,
                "unrealized_pnl": 0.0, "strategy_code": row["trading_style"] or "",
            })
            holding["quantity"] += row["quantity"]
            holding["market_value"] += row["market_value_base"]
            holding["unrealized_pnl"] += row["pnl_base"]
    return list(holdings.values())
