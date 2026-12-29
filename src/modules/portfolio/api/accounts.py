"""账户和持仓管理 API"""
import asyncio
import logging
from fastapi import APIRouter, Depends
from pydantic import BaseModel, FiniteFloat, field_validator
from sqlalchemy import func, update
from typing import Literal
from sqlalchemy.orm import Session

from datetime import datetime, timedelta, timezone

from src.platform.persistence.database import get_db
from src.platform.persistence.models import Account, PriceAlertRule, Position, Stock
from src.modules.portfolio.quantity import validate_position_quantity
from src.platform.marketdata.marketdata_client import md_quote_rows
from src.platform.marketdata.collectors.market_http import TTLCache
from src.platform.marketdata.fx_service import CashCurrency, decimal_amount, fx_service
from src.platform.markets.scope import read_scope, require_enabled, require_current_scope
from src.modules.portfolio.portfolio_benchmark import benchmark_options
from src.modules.portfolio.repository import position_query
from src.modules.portfolio.valuation import (
    amount, diagnostic_holdings, fetch_quotes, stock_currency, value_portfolio,
)
from src.platform.markets.registry import get_market
from src.platform.marketdata.quote_display import daily_quote_fields
from src.web.errors import ai_api_error, api_error

logger = logging.getLogger(__name__)
router = APIRouter()
private_router = APIRouter()

# ========== Pydantic Models ==========

class AccountCreate(BaseModel):
    name: str
    available_funds: FiniteFloat = 0
    cash_currency: CashCurrency = "CNY"


class AccountUpdate(BaseModel):
    name: str | None = None
    available_funds: FiniteFloat | None = None
    enabled: bool | None = None
    cash_currency: CashCurrency | None = None


class CashCurrencyCorrection(BaseModel):
    expected_balance: FiniteFloat
    expected_currency: CashCurrency
    cash_currency: CashCurrency


class AccountResponse(BaseModel):
    id: int
    name: str
    available_funds: float | None
    enabled: bool
    cash_currency: CashCurrency

    class Config:
        from_attributes = True


class PositionCreate(BaseModel):
    account_id: int
    stock_id: int
    cost_price: FiniteFloat
    quantity: float
    invested_amount: FiniteFloat | None = None
    trading_style: str | None = None  # short: 短线, swing: 波段, long: 长线

    @field_validator("quantity")
    @classmethod
    def _check_quantity(cls, value: float) -> float:
        return validate_position_quantity(value)


class PositionUpdate(BaseModel):
    cost_price: FiniteFloat | None = None
    quantity: float | None = None
    invested_amount: FiniteFloat | None = None
    trading_style: str | None = None

    @field_validator("quantity")
    @classmethod
    def _check_quantity(cls, value: float | None) -> float | None:
        if value is None:
            return None
        return validate_position_quantity(value)


class PositionResponse(BaseModel):
    id: int
    account_id: int
    stock_id: int
    cost_price: float
    quantity: float
    invested_amount: float | None
    sort_order: int
    trading_style: str | None
    # 关联信息
    account_name: str | None = None
    stock_symbol: str | None = None
    stock_name: str | None = None

    class Config:
        from_attributes = True


class PositionReorderItem(BaseModel):
    id: int
    sort_order: int


class PositionReorderRequest(BaseModel):
    items: list[PositionReorderItem]


# ========== Account Endpoints ==========

@router.get("/accounts", response_model=list[AccountResponse])
def list_accounts(db: Session = Depends(get_db), amounts: Literal["cny", "native"] = "cny"):
    """获取所有账户"""
    accounts = db.query(Account).order_by(Account.id).all()
    if amounts == "native":
        return accounts
    fx = fx_service.snapshot({a.cash_currency for a in accounts if a.available_funds}, "CNY")
    return [_cash_for_api(a, fx) for a in accounts]


def _cash_for_api(account, fx):
    raw = decimal_amount(account.available_funds or 0)
    rate = fx.rate(account.cash_currency)
    if raw == 0:
        converted = 0
    elif account.cash_currency == fx.target:
        # Released clients read this view and write it back: CNY cash is reported as stored.
        converted = float(raw)
    else:
        converted = amount(raw * rate) if raw is not None and rate is not None else None
    return {"id": account.id, "name": account.name, "enabled": account.enabled, "cash_currency": "CNY",
            "available_funds": converted}


@router.get("/accounts/{account_id}", response_model=AccountResponse)
def get_account(account_id: int, db: Session = Depends(get_db), amounts: Literal["cny", "native"] = "cny"):
    """获取单个账户"""
    account = db.query(Account).filter(Account.id == account_id).first()
    if not account:
        raise api_error(404, "account_not_found", "账户不存在")
    if amounts == "native":
        return account
    return _cash_for_api(account, fx_service.snapshot({account.cash_currency}, "CNY",
                                                       refresh=bool(account.available_funds)))


@router.post("/accounts", response_model=AccountResponse)
def create_account(data: AccountCreate, db: Session = Depends(get_db)):
    """创建账户"""
    account = Account(name=data.name, available_funds=data.available_funds, cash_currency=data.cash_currency)
    db.add(account)
    db.commit()
    db.refresh(account)
    logger.info(f"创建账户: {account.name}")
    return account


@router.put("/accounts/{account_id}", response_model=AccountResponse)
def update_account(account_id: int, data: AccountUpdate, db: Session = Depends(get_db)):
    """更新账户"""
    account = db.query(Account).filter(Account.id == account_id).first()
    if not account:
        raise api_error(404, "account_not_found", "账户不存在")
    if (data.cash_currency is not None and data.cash_currency != account.cash_currency) or (
        data.available_funds is not None and data.cash_currency is None and account.cash_currency != "CNY"
    ):
        raise api_error(409, "cash_currency_mismatch", "账户现金金额必须以当前现金币种提交")

    changes = data.model_dump(exclude_none=True, exclude={"cash_currency"})
    if changes and db.execute(update(Account).where(
        Account.id == account_id, Account.cash_currency == account.cash_currency,
    ).values(**changes)).rowcount != 1:
        raise api_error(409, "cash_currency_mismatch", "账户现金币种已更改，请重新加载")

    db.commit()
    db.refresh(account)
    logger.info("更新账户: %s", account.name)
    return account

@private_router.post("/accounts/{account_id}/correct-cash-currency", response_model=AccountResponse)
def correct_cash_currency(account_id: int, data: CashCurrencyCorrection, db: Session = Depends(get_db)):
    account = db.get(Account, account_id)
    if not account:
        raise api_error(404, "account_not_found", "账户不存在")
    corrected = db.execute(update(Account).where(
        Account.id == account_id, Account.cash_currency == data.expected_currency,
        func.coalesce(Account.available_funds, 0) == data.expected_balance,
    ).values(cash_currency=data.cash_currency)).rowcount
    if corrected != 1:
        raise api_error(409, "cash_currency_mismatch", "账户现金金额或币种已更改，请重新加载")
    previous = data.expected_currency
    db.commit()
    db.refresh(account)
    _PORTFOLIO_RESULT_CACHE.clear()
    logger.info("Corrected account %s cash currency from %s to %s", account_id, previous, data.cash_currency)
    return account


@router.delete("/accounts/{account_id}")
def delete_account(account_id: int, db: Session = Depends(get_db)):
    """删除账户（会同时删除该账户的所有持仓）"""
    scope = require_current_scope(db, read_scope(db))
    account = db.query(Account).filter(Account.id == account_id).first()
    if not account:
        raise api_error(404, "account_not_found", "账户不存在")
    for market, in db.query(Stock.market).join(Position).filter(Position.account_id == account_id).distinct():
        require_enabled(scope, market)

    # Read relationship-independent values before commit.  SQLAlchemy expires
    # and detaches deleted instances, so accessing ``account.name`` after the
    # commit may trigger a lazy load and raise DetachedInstanceError.
    account_name = account.name
    db.delete(account)
    db.commit()
    logger.info("删除账户: %s", account_name)
    return {"success": True}


# ========== Position Endpoints ==========

@router.get("/positions", response_model=list[PositionResponse])
def list_positions(
    account_id: int | None = None,
    stock_id: int | None = None,
    db: Session = Depends(get_db)
):
    """获取持仓列表，可按账户或股票筛选"""
    scope = read_scope(db)
    # This list keeps the positions of disabled accounts, as it always has; the portfolio views
    # leave those out. Positions of switched-off markets are listed by the archive endpoints.
    query = db.query(Position, Stock).join(Stock, Position.stock_id == Stock.id).filter(
        Stock.market.in_(scope.enabled_ids))
    if account_id is not None:
        query = query.filter(Position.account_id == account_id)
    if stock_id:
        query = query.filter(Position.stock_id == stock_id)

    positions = query.order_by(Position.account_id.asc(), Position.sort_order.asc(), Position.id.asc()).all()
    result = []
    for pos, stock in positions:
        result.append({
            "id": pos.id,
            "account_id": pos.account_id,
            "stock_id": pos.stock_id,
            "cost_price": pos.cost_price,
            "quantity": pos.quantity,
            "invested_amount": pos.invested_amount,
            "sort_order": pos.sort_order or 0,
            "trading_style": pos.trading_style,
            "account_name": pos.account.name if pos.account else None,
            "stock_symbol": stock.symbol,
            "stock_name": stock.name,
        })
    return result


@router.post("/positions", response_model=PositionResponse)
def create_position(data: PositionCreate, db: Session = Depends(get_db)):
    """创建持仓"""
    # 检查账户和股票是否存在
    account = db.query(Account).filter(Account.id == data.account_id).first()
    if not account:
        raise api_error(400, "account_not_found", "账户不存在")

    stock = db.query(Stock).filter(Stock.id == data.stock_id).first()
    if not stock:
        raise api_error(400, "stock_not_found", "股票不存在")
    require_enabled(require_current_scope(db, read_scope(db)), stock.market)

    # 检查是否已存在该账户的该股票持仓
    existing = db.query(Position).filter(
        Position.account_id == data.account_id,
        Position.stock_id == data.stock_id,
    ).first()
    if existing:
        raise api_error(400, "position_already_exists", f"账户 {account.name} 已有 {stock.name} 的持仓，请编辑现有持仓")

    max_order = db.query(func.max(Position.sort_order)).filter(
        Position.account_id == data.account_id
    ).scalar() or 0

    position = Position(
        account_id=data.account_id,
        stock_id=data.stock_id,
        cost_price=data.cost_price,
        quantity=data.quantity,
        invested_amount=data.invested_amount,
        sort_order=int(max_order) + 1,
        trading_style=data.trading_style,
    )
    db.add(position)
    db.commit()
    db.refresh(position)

    logger.info(f"创建持仓: {account.name} - {stock.name}")
    return {
        "id": position.id,
        "account_id": position.account_id,
        "stock_id": position.stock_id,
        "cost_price": position.cost_price,
        "quantity": position.quantity,
        "invested_amount": position.invested_amount,
        "sort_order": position.sort_order or 0,
        "trading_style": position.trading_style,
        "account_name": account.name,
        "stock_symbol": stock.symbol,
        "stock_name": stock.name,
    }


@router.put("/positions/{position_id}", response_model=PositionResponse)
def update_position(position_id: int, data: PositionUpdate, db: Session = Depends(get_db)):
    """更新持仓"""
    position = db.query(Position).filter(Position.id == position_id).first()
    if not position:
        raise api_error(404, "position_not_found", "持仓不存在")
    require_enabled(require_current_scope(db, read_scope(db)), position.stock.market)

    if data.cost_price is not None:
        position.cost_price = data.cost_price
    if data.quantity is not None:
        position.quantity = data.quantity
    if "invested_amount" in data.model_fields_set:
        position.invested_amount = data.invested_amount
    if data.trading_style is not None:
        # 空字符串表示清空，设为 None
        position.trading_style = data.trading_style if data.trading_style else None

    db.commit()
    db.refresh(position)

    logger.info(f"更新持仓: {position.account.name} - {position.stock.name}")
    return {
        "id": position.id,
        "account_id": position.account_id,
        "stock_id": position.stock_id,
        "cost_price": position.cost_price,
        "quantity": position.quantity,
        "invested_amount": position.invested_amount,
        "sort_order": position.sort_order or 0,
        "trading_style": position.trading_style,
        "account_name": position.account.name,
        "stock_symbol": position.stock.symbol,
        "stock_name": position.stock.name,
    }


@router.delete("/positions/{position_id}")
def delete_position(position_id: int, db: Session = Depends(get_db)):
    """删除持仓"""
    position = db.query(Position).filter(Position.id == position_id).first()
    if not position:
        raise api_error(404, "position_not_found", "持仓不存在")
    require_enabled(require_current_scope(db, read_scope(db)), position.stock.market)

    # Capture lazy relationships before the row is deleted/committed.  The
    # deleted Position is no longer session-bound afterwards; logging its
    # relationships at that point can raise DetachedInstanceError.
    account_name = position.account.name if position.account else "未知账户"
    stock_name = position.stock.name if position.stock else "未知股票"
    db.delete(position)
    db.commit()
    logger.info("删除持仓: %s - %s", account_name, stock_name)
    return {"success": True}


@router.put("/positions/reorder/batch")
def reorder_positions(data: PositionReorderRequest, db: Session = Depends(get_db)):
    """批量更新持仓排序"""
    if not data.items:
        return {"updated": 0}
    ids = [int(x.id) for x in data.items]
    rows = db.query(Position).filter(Position.id.in_(ids)).all()
    scope = require_current_scope(db, read_scope(db))
    for row in rows:
        require_enabled(scope, row.stock.market)
    row_map = {r.id: r for r in rows}
    updated = 0
    for item in data.items:
        row = row_map.get(int(item.id))
        if not row:
            continue
        row.sort_order = int(item.sort_order)
        updated += 1
    db.commit()
    return {"updated": updated}


# ========== Portfolio Summary ==========

def _legacy_summary(summary, fx, quotes):
    totals_keys = {
        "total_market_value": "market_value", "total_cost": "cost", "total_pnl": "unrealized_pnl",
        "total_daily_pnl": "daily_pnl", "available_funds": "cash", "total_assets": "assets",
    }

    def legacy_total(total):
        return {
            **{name: total[key]["value"] if total[key]["coverage"] == "complete" else total[key]["known_value"]
               for name, key in totals_keys.items()},
            "total_pnl_pct": total["unrealized_pnl_pct"] or 0,
            "coverage": {key: total[key]["coverage"] for key in totals_keys.values()},
        }

    accounts = []
    for account in summary["accounts"]:
        positions = [
            {**row, "market_value_cny": row["market_value_base"], "current_price_cny": row["current_price_base"],
             "pnl": row["pnl_base"], "daily_pnl": row["daily_pnl_base"],
             "exchange_rate": None if row["currency"] == "CNY" else row["exchange_rate"]}
            for row in account["positions"]
        ]
        accounts.append({
            "id": account["id"], "name": account["name"], "cash_currency": account["cash"]["currency"],
            **legacy_total(account["total"]), "positions": positions,
        })

    counts = {}
    for _, symbol in quotes:
        counts[symbol] = counts.get(symbol, 0) + 1
    mapped_quotes = {
        symbol: {"current_price": quote.get("current_price"), **daily_quote_fields(market, quote)}
        for (market, symbol), quote in quotes.items() if counts[symbol] == 1
    }
    return {**summary, "accounts": accounts, "total": legacy_total(summary["total"]), "quotes": mapped_quotes,
            "exchange_rates": {f"{currency}_CNY": (float(rate) if rate is not None else None)
                               for currency in ("HKD", "USD") if (rate := fx.rate(currency)) is not None}}


@router.get("/portfolio/summary")
def get_portfolio_summary(
    account_id: int | None = None,
    include_quotes: bool = True,
    refresh_exchange_rates: bool = True,
    db: Session = Depends(get_db),
    valuation: Literal["legacy", "base"] = "legacy",
):
    scope = read_scope(db)
    target = scope.base_currency if valuation == "base" else "CNY"
    summary, fx, quotes = value_portfolio(
        db, scope, target=target, account_id=account_id, include_quotes=include_quotes,
        refresh_fx=refresh_exchange_rates, quote_loader=_fetch_quotes_for_stocks,
    )
    account_rows = {row["id"]: row for row in summary["accounts"]}
    counts = ("disabled_position_count", "unavailable_position_count")
    for key in counts:
        summary[key] = 0
        for row in account_rows.values():
            row[key] = 0
    hidden_counts = (
        position_query(db, account_id)
        .with_entities(Position.account_id, Stock.market, func.count(Position.id))
        .filter(Stock.market.notin_(scope.enabled_ids))
        .group_by(Position.account_id, Stock.market)
    )
    for aid, market, count in hidden_counts:
        key = "disabled_position_count" if market in scope.disabled_ids else "unavailable_position_count"
        if aid in account_rows:
            account_rows[aid][key] += count
        summary[key] += count
    summary.update(
        revision=scope.revision, catalog_version=scope.catalog_version, enabled_ids=list(scope.enabled_ids),
        base_currency=target, fx_snapshot=fx.as_dict(),
    )
    if valuation == "base":
        return summary
    return _legacy_summary(summary, fx, quotes)


def _archived_positions(db, account_id, market, *, unavailable):
    scope = read_scope(db)
    condition = Stock.market.notin_(scope.installed_ids) if unavailable else Stock.market.in_(scope.disabled_ids)
    query = position_query(db, account_id).filter(condition)
    if market:
        query = query.filter(Stock.market == market)
    items = [
        {
            "id": position.id, "stock_id": stock.id, "account_id": position.account_id,
            "account_name": position.account.name, "market": stock.market, "symbol": stock.symbol,
            "name": stock.name, "quantity": position.quantity, "cost_price": position.cost_price,
            "currency": stock_currency(stock),
            "cost_amount": amount(decimal_amount(position.quantity) * decimal_amount(position.cost_price)),
        }
        for position, stock in query.order_by(Position.account_id, Position.sort_order, Position.id)
    ]
    return {"revision": scope.revision, "catalog_version": scope.catalog_version, "items": items}


@private_router.get("/portfolio/disabled-positions")
def get_disabled_positions(account_id: int | None = None, market: str | None = None, db: Session = Depends(get_db)):
    return _archived_positions(db, account_id, market, unavailable=False)


@private_router.get("/portfolio/unavailable-positions")
def get_unavailable_positions(account_id: int | None = None, market: str | None = None, db: Session = Depends(get_db)):
    return _archived_positions(db, account_id, market, unavailable=True)


def _fetch_quotes_for_stocks(stocks: list[Stock]) -> dict[tuple[str, str], dict]:
    return fetch_quotes(stocks, fetch=md_quote_rows)


# 组合基准/归因结果缓存:重建全持仓 NAV 很贵(逐只拉 K 线),按持仓指纹缓存结果。
# 持仓变动即失效(指纹变);失败/空结果不缓存,避免把瞬时故障冻住 10 分钟。
_PORTFOLIO_RESULT_CACHE = TTLCache(default_ttl_sec=600.0)


def _holdings_signature(db: Session) -> str:
    scope = read_scope(db)
    rows = (
        position_query(db)
        .with_entities(Position.stock_id, Position.quantity, Stock.market)
        .filter(Stock.market.in_(scope.enabled_ids))
        .all()
    )
    if not rows:
        return ""
    quantities = {}
    for stock_id, quantity, _ in rows:
        quantities[stock_id] = quantities.get(stock_id, 0.0) + quantity
    currencies = {get_market(market).currency for _, _, market in rows}
    fx = fx_service.snapshot(currencies, scope.base_currency, refresh=False)
    signature = ";".join(f"{sid}:{quantities[sid]:g}" for sid in sorted(quantities))
    return f"{scope.revision}:{scope.catalog_version}:{scope.base_currency}:{fx.as_dict()['id']}:{signature}"


def _gather_holdings(db: Session) -> list[dict] | None:
    scope = read_scope(db)
    summary, _, _ = value_portfolio(db, scope, target=scope.base_currency, quote_loader=_fetch_quotes_for_stocks)
    return diagnostic_holdings(summary)


@router.get("/portfolio/diagnostics")
def portfolio_diagnostics(db: Session = Depends(get_db)):
    """真实持仓组合诊断:集中度(HHI)/最大单仓/市场分布/风险提示(只读)。"""
    from src.modules.portfolio.portfolio_diagnostics import diagnose_positions

    holdings = _gather_holdings(db)
    scope = read_scope(db)
    if holdings is None:
        return {"empty": True, "reason": "valuation_unavailable", "currency": scope.base_currency}
    return {**diagnose_positions(holdings), "currency": scope.base_currency}


@router.get("/portfolio/benchmark")
def portfolio_benchmark(
    days: int = 60, benchmark: str | None = None, db: Session = Depends(get_db)
):
    """真实持仓组合 vs 基准:超额收益/信息比率/相对回撤 + 归一化净值曲线。"""
    from src.modules.portfolio.portfolio_benchmark import (
        build_portfolio_benchmark,
    )

    days = max(20, min(int(days), 250))
    options = benchmark_options(read_scope(db).enabled_ids)
    bcode = benchmark or next(iter(options), None)
    if bcode not in options or bcode is None:
        return {"empty": True, "reason": "benchmark_unavailable", "benchmarks": options}
    sig = _holdings_signature(db)
    if not sig:
        return {"empty": True, "reason": "no_holdings"}
    ckey = f"bench:{days}:{bcode}:{sig}"
    cached = _PORTFOLIO_RESULT_CACHE.get(ckey)
    if cached is not None:
        return cached

    holdings = _gather_holdings(db)
    if holdings is None:
        return {"empty": True, "reason": "valuation_unavailable"}
    if not holdings:
        return {"empty": True, "reason": "no_holdings"}
    res = build_portfolio_benchmark(holdings, days=days, benchmark_code=bcode)
    if not res:
        # 失败/数据不足不缓存,下轮可重试(由 K 线负缓存兜住打爆)
        return {"empty": True, "reason": "insufficient_data"}
    _PORTFOLIO_RESULT_CACHE.set(ckey, res)
    return res


@router.get("/portfolio/todos")
def portfolio_todos(db: Session = Depends(get_db)):
    """首页空态待办:持仓但未设提醒 / 提醒即将到期(可行动,盘后也不空)。"""
    todos: list[dict] = []
    enabled_ids = read_scope(db).enabled_ids
    held_ids = {row[0] for row in position_query(db).with_entities(Position.stock_id)
                .filter(Stock.market.in_(enabled_ids)).distinct()}
    if held_ids:
        ruled = {
            r.stock_id
            for r in db.query(PriceAlertRule)
            .filter(PriceAlertRule.enabled == True, PriceAlertRule.stock_id.in_(held_ids))  # noqa: E712
            .all()
        }
        for sid in held_ids - ruled:
            stock = db.query(Stock).filter(Stock.id == sid).first()
            if stock:
                todos.append(
                    {
                        "type": "no_alert",
                        "symbol": stock.symbol,
                        "market": stock.market,
                        "name": stock.name,
                        "message": f"{stock.name} 持仓中,未设价格提醒",
                    }
                )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    soon = now + timedelta(days=3)
    expiring = (
        db.query(PriceAlertRule)
        .join(Stock, Stock.id == PriceAlertRule.stock_id)
        .filter(
            Stock.market.in_(enabled_ids),
            PriceAlertRule.enabled == True,  # noqa: E712
            PriceAlertRule.expire_at.isnot(None),
            PriceAlertRule.expire_at >= now,
            PriceAlertRule.expire_at <= soon,
        )
        .all()
    )
    for r in expiring:
        stock = db.query(Stock).filter(Stock.id == r.stock_id).first()
        todos.append(
            {
                "type": "alert_expiring",
                "symbol": stock.symbol if stock else "",
                "market": stock.market if stock else "CN",
                "name": r.name or "",
                "message": f"{(r.name or '提醒')} 即将到期",
            }
        )

    return {"todos": todos[:10], "count": len(todos)}


@router.get("/portfolio/attribution")
def portfolio_attribution(days: int = 60, benchmark: str | None = None, db: Session = Depends(get_db)):
    """近 days 日各持仓对组合收益的贡献(谁拖累/贡献),降序。"""
    from src.modules.portfolio.portfolio_benchmark import build_attribution

    days = max(20, min(int(days), 250))
    options = benchmark_options(read_scope(db).enabled_ids)
    bcode = benchmark or next(iter(options), None)
    if bcode not in options or bcode is None:
        return {"items": [], "reason": "benchmark_unavailable", "benchmarks": options}
    sig = _holdings_signature(db)
    if not sig:
        return {"items": []}
    ckey = f"attr:{days}:{bcode}:{sig}"
    cached = _PORTFOLIO_RESULT_CACHE.get(ckey)
    if cached is not None:
        return cached

    holdings = _gather_holdings(db)
    if holdings is None:
        return {"items": [], "reason": "valuation_unavailable"}
    if not holdings:
        return {"items": []}
    items = build_attribution(holdings, days=days, benchmark_code=bcode)
    result = {"items": items}
    if items:  # 空结果不缓存,下轮可重试
        _PORTFOLIO_RESULT_CACHE.set(ckey, result)
    return result


def _gather_account_totals(db: Session, *, market_value: float) -> dict:
    """Calculate total equity and exposure from complete enabled-account cash."""
    scope = read_scope(db)
    summary, _, _ = value_portfolio(db, scope, target=scope.base_currency, include_quotes=False)
    cash = summary["total"]["cash"]["value"]
    if cash is None:
        return {"available_funds": None, "total_assets": None, "equity_ratio": None}
    total = market_value + cash
    return {
        "available_funds": round(cash, 2),
        "total_assets": round(total, 2),
        "equity_ratio": market_value / total if total > 0 else None,
    }


def _prepare_portfolio_review(model_id, bind):
    """Own the session and all blocking market-data work in the worker."""
    with Session(bind) as db:
        from src.modules.portfolio.portfolio_benchmark import build_attribution, build_portfolio_benchmark
        from src.modules.portfolio.portfolio_diagnostics import diagnose_positions
        from src.platform.ai.ai_failover import get_configured_failover_client
        from src.platform.language import resolve_report_language

        holdings = _gather_holdings(db)
        if holdings is None:
            return {"empty": True, "reason": "valuation_unavailable"}
        if not holdings:
            return {"empty": True, "reason": "no_holdings"}

        diag = diagnose_positions(holdings)
        totals = _gather_account_totals(db, market_value=diag["total_market_value"])
        if totals["available_funds"] is None:
            return {"empty": True, "reason": "valuation_unavailable"}
        scope = read_scope(db)
        currency = scope.base_currency
        benchmark = next(iter(benchmark_options(scope.enabled_ids)), None)
        bench = (build_portfolio_benchmark(holdings, days=60, benchmark_code=benchmark) or {}) if benchmark else {}
        attr = build_attribution(holdings, days=60, benchmark_code=benchmark) if benchmark else []
        top = attr[:3]
        worst = list(reversed(attr[-3:])) if len(attr) > 3 else []

        english = resolve_report_language(db) == "en-US"
        lines = (
            [
                f"{diag['position_count']} holdings; market value {diag['total_market_value']:.0f} {currency}; unrealized P&L {diag['total_unrealized_pnl']:.0f} {currency}",
                f"Concentration within invested capital: HHI {diag['hhi']}; largest position {diag['max_weight'] * 100:.0f}%",
                f"Total assets across enabled accounts: {totals['total_assets']:.0f} {currency} (cash/available funds {totals['available_funds']:.0f} {currency})",
                (f"Total-asset exposure: equities are {totals['equity_ratio'] * 100:.1f}% of total assets"
                 if totals['equity_ratio'] is not None else "Total-asset exposure: unavailable because total assets are not positive"),
            ]
            if english
            else [
                f"持仓 {diag['position_count']} 只,总市值 {diag['total_market_value']:.0f},浮盈 {diag['total_unrealized_pnl']:.0f}",
                f"持仓内部集中度 HHI {diag['hhi']},最大单仓占已投资金额 {diag['max_weight'] * 100:.0f}%",
                f"启用账户总资产 {totals['total_assets']:.0f} {currency}（现金/可用资金 {totals['available_funds']:.0f} {currency}）",
                (f"总资产敞口：权益类仓位占总资产 {totals['equity_ratio'] * 100:.1f}%"
                 if totals['equity_ratio'] is not None else "总资产敞口：总资产非正，比例不可计算"),
            ]
        )
        if bench.get("excess_return") is not None:
            label = bench.get("benchmark_code") or bench.get("benchmark_label", "benchmark" if english else "基准")
            lines.append(
                (f"Last 60 days vs {label}: excess return {bench['excess_return']}% "
                 f"(portfolio {bench.get('portfolio_return')}% / benchmark {bench.get('benchmark_return')}%); "
                 f"relative drawdown {bench.get('relative_drawdown')}%")
                if english
                else f"近60日 vs {label}:超额 {bench['excess_return']}%"
                     f"(组合 {bench.get('portfolio_return')}% / 基准 {bench.get('benchmark_return')}%),"
                     f"相对回撤 {bench.get('relative_drawdown')}%"
            )
        if diag.get("by_market"):
            prefix = f"Market distribution within holdings ({currency}): " if english else f"持仓内部市场分布（市值 {currency}）："
            lines.append(prefix + ", ".join(f"{k} {v:.0f}" for k, v in diag["by_market"].items()))
        if diag.get("alerts"):
            if english:
                details = diag.get("alert_details") or []
                localized_alerts = []
                for detail in details:
                    if detail.get("code") == "single_concentration":
                        localized_alerts.append(f"largest position is {detail.get('weight')}%")
                    elif detail.get("code") == "hhi_concentration":
                        localized_alerts.append(f"high concentration (HHI={detail.get('hhi')})")
                    elif detail.get("code") == "too_few_positions":
                        localized_alerts.append(f"only {detail.get('count')} holdings")
                    elif detail.get("code") == "market_concentration":
                        localized_alerts.append(f"{detail.get('market')} exposure is {detail.get('weight')}%")
                lines.append("Risk flags: " + "; ".join(localized_alerts))
            else:
                lines.append("风险提示:" + "; ".join(diag["alerts"]))
        if top:
            lines.append(("Top contributors: " if english else "贡献最大:") + ", ".join(f"{r['name']}({r['contribution_pct']:+.2f}%)" for r in top))
        if worst:
            lines.append(("Largest drags: " if english else "拖累最大:") + ", ".join(f"{r['name']}({r['contribution_pct']:+.2f}%)" for r in worst))

        system_prompt = (
            (
                "You are a prudent portfolio adviser. Based on the supplied diagnostics, benchmark comparison, and attribution, write a concise health check and 2-3 actionable rebalancing suggestions in English. Distinguish concentration within invested capital from equity exposure relative to total assets. Never describe total-asset exposure using the within-holdings concentration percentage. Cash is the recorded available balance and is not broker-verified. If total assets are not positive, do not invent an exposure ratio. This is read-only analysis: do not place orders or promise returns. Use exactly this structure:\nHealth check: one-sentence summary\nSuggestions:\n- 2-3 concrete actions\nRisk: the largest risk in one sentence"
                if english
                else "你是稳健的组合顾问。基于给定的组合诊断/基准对比/个股归因,给一段简短体检 + 可执行调仓建议,"
                     "务必区分持仓内部集中度（已投资金额中的分布）和相对总资产的实际权益敞口。"
                     "不得用持仓内部的集中度百分比形容总资产敞口。现金按启用账户已录入的可用资金计算，未核验券商余额。"
                     "总资产非正时不得编造敞口比例；输出必须包含‘持仓内部集中度’和‘总资产敞口’两项。"
                     "只读分析、不下单、不承诺收益。严格格式:\n体检: 一句话总评\n建议:\n- (2~3 条具体可执行)\n风险: 一句话最大风险"
            )
        )
        user_content = ("Portfolio overview:\n" if english else "组合概况:\n") + "\n".join(lines)
        return {"client": get_configured_failover_client(db, model_id), "system_prompt": system_prompt,
                "user_content": user_content, "result": {"top": top, "worst": worst, "diagnostics": {**diag, "currency": currency}, "benchmark": bench, "account_totals": totals}}


@router.post("/portfolio/ai-review")
async def portfolio_ai_review(model_id: int | None = None, db: Session = Depends(get_db)):
    prepared = await asyncio.to_thread(_prepare_portfolio_review, model_id, db.get_bind())
    if prepared.get("empty"):
        return prepared
    try:
        content = await prepared["client"].chat(prepared["system_prompt"], prepared["user_content"], temperature=0.3)
    except Exception as e:
        logger.exception("AI 体检失败")
        raise ai_api_error(e) from e
    return {"content": content, **prepared["result"]}


class CsvImportRequest(BaseModel):
    csv_text: str
    default_account_id: int | None = None
    default_account_name: str | None = None
    create_missing_accounts: bool = True


class ScreenshotImportRequest(BaseModel):
    image_data_url: str
    default_account_id: int | None = None
    default_account_name: str | None = None
    create_missing_accounts: bool = True
    model_id: int | None = None


class PositionImportApplyRequest(BaseModel):
    positions: list[dict]
    default_account_id: int | None = None
    default_account_name: str | None = None
    create_missing_accounts: bool = True


@router.get("/positions/import/template")
def get_position_import_template():
    """返回标准持仓导入 CSV 模板。"""
    from src.modules.portfolio.position_import import CSV_TEMPLATE

    return {"filename": "panwatch-positions-template.csv", "content": CSV_TEMPLATE}


@router.post("/positions/import/parse-csv")
def parse_csv_position_import(body: CsvImportRequest, db: Session = Depends(get_db)):
    """解析 CSV / 粘贴表格并返回持仓导入预览（不写入数据库）。"""
    from src.modules.portfolio.position_import import (
        PositionImportError,
        parse_csv_positions,
        preview_or_apply_positions,
    )

    try:
        rows = parse_csv_positions(body.csv_text)
        return preview_or_apply_positions(
            db, rows, default_account_id=body.default_account_id,
            default_account_name=body.default_account_name,
            create_missing_accounts=body.create_missing_accounts, dry_run=True,
        )
    except PositionImportError as exc:
        raise api_error(exc.status_code, exc.code, str(exc)) from exc


@router.post("/positions/import/parse-screenshot")
async def parse_screenshot_position_import(body: ScreenshotImportRequest, db: Session = Depends(get_db)):
    """调用视觉模型解析券商持仓截图并返回导入预览（不写入数据库）。"""
    from src.modules.portfolio.position_import import (
        PositionImportError,
        extract_positions_from_screenshot,
        preview_or_apply_positions,
    )

    try:
        rows = await extract_positions_from_screenshot(db, body.image_data_url, model_id=body.model_id)
        return preview_or_apply_positions(
            db, rows, default_account_id=body.default_account_id,
            default_account_name=body.default_account_name,
            create_missing_accounts=body.create_missing_accounts, dry_run=True,
        )
    except PositionImportError as exc:
        raise api_error(exc.status_code, exc.code, str(exc)) from exc
    except Exception as exc:
        logger.exception("截图识别持仓失败")
        raise ai_api_error(exc) from exc


@router.post("/positions/import/apply")
def apply_position_import(body: PositionImportApplyRequest, db: Session = Depends(get_db)):
    """事务应用用户确认后的持仓导入清单，保留未列出的既有持仓。"""
    from src.modules.portfolio.position_import import PositionImportError, preview_or_apply_positions

    try:
        return preview_or_apply_positions(
            db, body.positions, default_account_id=body.default_account_id,
            default_account_name=body.default_account_name,
            create_missing_accounts=body.create_missing_accounts, dry_run=False,
        )
    except PositionImportError as exc:
        raise api_error(exc.status_code, exc.code, str(exc)) from exc
