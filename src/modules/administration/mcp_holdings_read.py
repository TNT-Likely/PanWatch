"""Read-only account and position tools for MCP."""

from sqlalchemy.orm import Session

from src.modules.administration.mcp_holdings import (
    _ACCOUNT_KIND, _MARKET_PROP, _SYMBOL_PROP, McpToolError, _clean_name,
    _find_live_account, _instrument_from_args, _kind, _live_payload,
    _position_payload, _positive_int, _resolve_market, _tool, position_key,
)
from src.platform.persistence.models import Account, PaperTradingAccount, PaperTradingPosition, Position


# Same default the paper-trading engine uses when an account has no allocation.
_PAPER_DEFAULT_ALLOCATIONS = {"CN": 0.5, "HK": 0.3, "US": 0.2}


def _paper_payload(account: PaperTradingAccount) -> dict:
    allocations = account.market_allocations or dict(_PAPER_DEFAULT_ALLOCATIONS)
    return {
        "id": account.id,
        "kind": "paper",
        "name": "模拟盘",
        "enabled": bool(account.enabled),
        "initial_capital": account.initial_capital,
        "current_capital": account.current_capital,
        "market_allocations": allocations,
        "excluded_markets": account.excluded_markets or [],
    }


def list_accounts(db: Session, args: dict) -> dict:
    kind = _kind(args.get("kind"), "all", allow_all=True)
    items: list[dict] = []
    if kind in ("all", "live"):
        accounts = db.query(Account).order_by(Account.id.asc()).all()
        items.extend(_live_payload(account) for account in accounts)
    if kind in ("all", "paper"):
        papers = db.query(PaperTradingAccount).order_by(PaperTradingAccount.id.asc()).all()
        items.extend(_paper_payload(account) for account in papers)
    return {"_summary": f"共 {len(items)} 个账户。", "accounts": items}


def _list_paper_positions(db: Session, args: dict) -> dict:
    query = db.query(PaperTradingPosition).filter(PaperTradingPosition.status == "open")
    symbol = None
    market = None
    if args.get("symbol"):
        symbol, market = _instrument_from_args(args)
    elif args.get("market"):
        market = _resolve_market(args.get("market"))
    if market:
        query = query.filter(PaperTradingPosition.stock_market == market)
    rows = query.order_by(PaperTradingPosition.id.asc()).all()
    if symbol:
        rows = [
            row for row in rows
            if position_key(row.stock_market, row.stock_symbol) == (market, symbol)
        ]
    items = [
        {
            "id": row.id,
            "kind": "paper",
            "symbol": row.stock_symbol,
            "name": row.stock_name,
            "market": row.stock_market,
            "quantity": row.quantity,
            "entry_price": row.entry_price,
            "status": row.status,
        }
        for row in rows
    ]
    return {"_summary": f"模拟盘未平仓 {len(items)} 条。MCP 不能修改这些持仓。", "positions": items}


def list_positions(db: Session, args: dict) -> dict:
    if _kind(args.get("kind"), "live") == "paper":
        return _list_paper_positions(db, args)
    query = db.query(Position)
    if args.get("account") or args.get("account_id"):
        name = _clean_name(args["account"], "account") if args.get("account") else None
        account_id = _positive_int(args["account_id"], "account_id") if args.get("account_id") else None
        account = _find_live_account(db, name=name, account_id=account_id)
        if account is None:
            raise McpToolError(f"账户不存在: {name}")
        query = query.filter(Position.account_id == account.id)
    symbol = None
    market = None
    if args.get("symbol") or args.get("market"):
        if args.get("symbol"):
            symbol, market = _instrument_from_args(args)
        else:
            market = _resolve_market(args.get("market"))
    rows = query.order_by(Position.account_id.asc(), Position.id.asc()).all()
    items = []
    for position in rows:
        stock = position.stock
        if stock is None:
            continue
        if market and stock.market != market:
            continue
        if symbol and position_key(stock.market, stock.symbol) != (market, symbol):
            continue
        items.append(_position_payload(position))
    return {"_summary": f"实盘持仓 {len(items)} 条。", "positions": items}



TOOLS = [
    _tool(
        "list_accounts",
        "列出实盘账户和模拟盘账户。实盘 kind=live，模拟盘 kind=paper，二者不是同一张表。",
        {"kind": {"type": "string", "enum": ["all", "live", "paper"], "default": "all"}},
    ),
    _tool(
        "list_positions",
        "列出持仓。默认只返回实盘。kind=paper 只读返回模拟盘未平仓持仓；模拟盘持仓不能通过 MCP 修改。",
        {
            "kind": {**_ACCOUNT_KIND, "default": "live"},
            "account": {"type": "string"},
            "account_id": {"type": "integer"},
            "market": _MARKET_PROP,
            "symbol": _SYMBOL_PROP,
        },
    ),
]

HANDLERS = {"list_accounts": list_accounts, "list_positions": list_positions}
