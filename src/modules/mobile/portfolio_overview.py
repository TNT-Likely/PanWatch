"""One consistent holdings and contribution snapshot for the mobile workspace."""

from datetime import UTC, datetime

from pydantic import AwareDatetime, FiniteFloat

from src.modules.mobile.fact_snapshots import PositionContribution, build_postmarket_snapshot
from src.modules.mobile.portfolio_metrics import Coverage, Metric
from src.modules.mobile.schemas import Holding, Portfolio
from src.platform.markets.registry import get_market


class PortfolioOverview(Portfolio):
    market_value_cny: FiniteFloat | None
    available_funds_cny: FiniteFloat
    cash_coverage: Coverage
    today_pnl: Metric
    contributions: list[PositionContribution]
    computed_at: AwareDatetime


def build_portfolio(summary: dict) -> Portfolio:
    def currency(position):
        definition = get_market(position["market"])
        return position.get("currency") or (definition.currency if definition else None)

    holdings = [
        Holding(
            symbol=position["symbol"],
            name=position["name"],
            market=position["market"],
            quantity=position["quantity"],
            market_value=position["market_value"],
            currency=currency(position),
            market_value_cny=position.get("market_value_cny"),
        )
        for account in summary["accounts"] for position in account["positions"]
    ]
    covered = sum(holding.market_value is not None for holding in holdings)
    valuation = summary["total"].get("coverage", {}).get("assets") or (
        "complete" if covered == len(holdings) else "partial" if covered else "unavailable"
    )
    return Portfolio(total_assets=summary["total"]["total_assets"], valuation=valuation, holdings=holdings)


def build_overview(summary: dict) -> PortfolioOverview:
    portfolio = build_portfolio(summary)
    facts = build_postmarket_snapshot(summary)
    total = summary["total"]
    return PortfolioOverview(
        **portfolio.model_dump(),
        market_value_cny=total["total_market_value"] if portfolio.valuation != "unavailable" else None,
        # The legacy summary carries the covered CNY cash subtotal even when FX coverage is incomplete.
        available_funds_cny=total["available_funds"],
        cash_coverage=total.get("coverage", {}).get("cash", "complete"),
        today_pnl=facts.total_daily_pnl,
        contributions=facts.contributions,
        computed_at=datetime.now(UTC),
    )
