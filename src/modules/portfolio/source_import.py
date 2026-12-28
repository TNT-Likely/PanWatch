"""Preview and apply file imports over the normal account and stock models."""

import hmac
import math
from collections import Counter
from decimal import Decimal, InvalidOperation
from secrets import token_urlsafe
from time import time

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from src.modules.portfolio.quantity import validate_position_quantity
from src.platform.marketdata.instruments import infer_asset_type
from src.platform.marketdata.stock_list import cached_security_catalog
from src.platform.markets.registry import get_registry
from src.platform.markets.resolver import resolve_symbol
from src.platform.markets.scope import read_scope
from src.platform.persistence.models import Account, Position, SourceImportBinding, SourceImportPreview, Stock
from src.web.errors import api_error


MAX_APPLY_ROWS = 100
PREVIEW_SECONDS = 30 * 60
RECEIPT_SECONDS = 24 * 60 * 60
MARKETS = {"CN", "HK", "US"}


def account_key(secret: str, source: str, account: str) -> str:
    message = f"panwatch-source-import:v1:{source}:{account}".encode()
    return hmac.digest(secret.encode(), message, "sha256").hex()


def _conflict():
    return api_error(409, "source_import_conflict", "导入目标已变更，请重新预览")


class ImportState:
    def __init__(self, db: Session, keys: set[str]):
        self.scope = read_scope(db)
        self.stocks = {}
        for stock in db.scalars(select(Stock).order_by(Stock.id)):
            self.stocks.setdefault((stock.market, stock.symbol), stock)
        self.bindings = {}
        if keys:
            self.bindings = {row.key: row for row in db.scalars(
                select(SourceImportBinding).where(SourceImportBinding.key.in_(keys))
            )}
        ids = {binding.account_id for binding in self.bindings.values()}
        self.accounts = {row.id: row for row in db.scalars(select(Account).where(Account.id.in_(ids)))} if ids else {}
        self.positions = {(row.account_id, row.stock_id): row for row in db.scalars(
            select(Position).where(Position.account_id.in_(ids))
        )} if ids else {}

    @property
    def market_revision(self) -> list[str]:
        return [self.scope.revision, self.scope.catalog_version]

    def objects(self, row: dict):
        stock = self.stocks.get((row["market"], row["symbol"]))
        binding = self.bindings.get(row.get("account_key"))
        account = self.accounts.get(binding.account_id) if binding else None
        position = self.positions.get((account.id, stock.id)) if account and stock else None
        return stock, binding, account, position

    def baseline(self, row: dict) -> list:
        stock, binding, account, position = self.objects(row)
        return [
            [stock.id, stock.asset_type] if stock else None,
            [binding.account_id, binding.as_of, binding.active] if binding else None,
            [account.id, account.enabled, account.name] if account else None,
            [position.id, position.quantity, position.cost_price, position.invested_amount] if position else None,
        ]


def _catalogue(state: ImportState) -> dict:
    samples = {
        (market.id, item.symbol): (item.symbol, item.asset_type)
        for market in get_registry().list() for item in market.samples if market.id in MARKETS
    }
    for security in cached_security_catalog(state.scope.enabled_ids):
        samples[(security["market"], security["symbol"])] = (security["name"], security["asset_type"])
    samples.update({key: (stock.name, stock.asset_type) for key, stock in state.stocks.items()})
    return samples


def _identify(row: dict, scope, catalogue: dict, override: str | None) -> str | None:
    original = row.get("market")
    if override and original and override != original:
        return "invalid_symbol"
    try:
        refs = [ref for ref in resolve_symbol(row["symbol"], original or override) if ref.market in MARKETS]
    except ValueError:
        return "invalid_symbol"
    if not refs:
        return "invalid_symbol"
    if (original or override) and not scope.contains(refs[0].market):
        return "market_disabled"
    supported = [ref for ref in refs if scope.contains(ref.market)]
    known = [ref for ref in supported if (ref.market, ref.symbol) in catalogue]
    if not supported:
        return "market_disabled"
    if not original and not override and len(refs) > 1:
        row["market_options"] = [ref.market for ref in supported]
        return "ambiguous_market"
    ref = supported[0]
    if not known and not row.get("asset_type"):
        return "instrument_not_found"
    name, asset_type = catalogue.get((ref.market, ref.symbol), (row.get("name") or ref.symbol, None))
    row.update(market=ref.market, symbol=ref.symbol, name=name,
               asset_type=infer_asset_type(name, asset_type or row.get("asset_type")), native_currency=ref.currency)
    return None


def _number(raw) -> Decimal:
    if not isinstance(raw, str) or len(raw) > 48:
        raise ValueError
    result = Decimal(raw)
    if not result.is_finite() or not math.isfinite(float(result)) or result < 0:
        raise ValueError
    if result and not float(result):
        raise ValueError
    return result


def _position_status(row: dict, state: ImportState, rebind: set[str]) -> tuple[str, str | None]:
    _, binding, account, position = state.objects(row)
    if account and not account.enabled:
        return "needs_review", "account_disabled"
    if binding and not binding.active and binding.key not in rebind:
        return "needs_review", "binding_detached"
    if binding and row["as_of"] < binding.as_of:
        return "needs_review", "stale_snapshot"
    if row.get("currency") != row.pop("native_currency"):
        return "needs_review", "currency_mismatch"
    try:
        number = _number(row.get("quantity"))
        if Decimal(str(float(number))) != number:
            raise ValueError
        row["quantity"] = validate_position_quantity(str(number))
    except (ArithmeticError, ValueError):
        return "needs_review", "invalid_quantity"
    if not row.get("cost_price"):
        return "needs_review", "cost_required"
    try:
        row["cost_price"] = float(_number(row["cost_price"]))
        if not math.isfinite(row["quantity"] * row["cost_price"]):
            raise ValueError
    except (InvalidOperation, OverflowError, ValueError):
        return "needs_review", "invalid_cost"
    if position is None:
        return "new", None
    row.update(previous_quantity=position.quantity, previous_cost_price=position.cost_price)
    if (position.quantity, position.cost_price) == (row["quantity"], row["cost_price"]):
        if binding and not binding.active and binding.key in rebind:
            return "update", "binding_reconnect"
        return "unchanged", None
    if position.invested_amount is not None:
        return "needs_review", "manual_investment"
    return "update", None


def prepare_import(db: Session, source: str, rows: list[dict], *, owner: str, secret: str,
                   overrides: dict[str, str], selected: list[str] | None, watch_only: set[str], rebind: set[str]) -> dict:
    for row in rows:
        if "account" in row:
            row["account_key"] = account_key(secret, source, row.pop("account"))
    keys = {row["account_key"] for row in rows if "account_key" in row}
    state = ImportState(db, keys)
    catalogue = _catalogue(state)
    accounts = {}
    seen = {}
    for row in rows:
        key = row.get("account_key")
        if key and key not in accounts:
            binding = state.bindings.get(key)
            account = state.accounts.get(binding.account_id) if binding else None
            accounts[key] = {
                "key": key, "name": account.name if account else row["account_name"], "as_of": row["as_of"],
                "target_id": account.id if account and (binding.active or key in rebind) else None,
                "detached_id": account.id if account and not binding.active else None,
                "warning": "same_date" if binding and row["as_of"] == binding.as_of and source == "ibkr" else None,
            }
        reason = row.get("reason") or _identify(row, state.scope, catalogue, overrides.get(row["id"]))
        if reason:
            row.update(status="needs_review" if reason in {"ambiguous_market", "instrument_not_found"} else "skipped",
                       reason=reason)
            continue
        identity = (key, row["market"], row["symbol"])
        position_row = bool(key)
        if identity in seen:
            first = seen[identity]
            if position_row:
                first.update(status="needs_review", reason="conflicting_row", can_watch=False)
            row.update(status="needs_review" if position_row else "skipped",
                       reason="conflicting_row" if position_row else "duplicate")
            continue
        seen[identity] = row
        stock = state.stocks.get(identity[1:])
        if position_row:
            status, reason = _position_status(row, state, rebind)
            row.update(status=status, reason=reason, can_watch=stock is None and status == "needs_review")
        else:
            row.update(status="unchanged" if stock else "new", reason="existing_watch" if stock else None)
    selected_ids = set(selected) if selected is not None else {row["id"] for row in rows}
    actions = []
    for row in rows:
        if row["id"] not in selected_ids:
            continue
        if row["id"] in watch_only and row.get("can_watch"):
            action = {field: row[field] for field in ("market", "symbol", "name", "asset_type")}
        elif row["status"] in {"new", "update"}:
            action = {field: row[field] for field in ("market", "symbol", "name", "asset_type")}
            if row.get("account_key"):
                for field in ("account_key", "account_name", "as_of", "quantity", "cost_price"):
                    action[field] = row[field]
                if row.get("reason") == "binding_reconnect":
                    action["binding_only"] = True
        else:
            continue
        action["baseline"] = state.baseline(action)
        actions.append(action)
    now = int(time())
    db.execute(delete(SourceImportPreview).where(SourceImportPreview.expires_at <= now))
    token = token_urlsafe(24)
    counts = Counter(row["status"] for row in rows)
    db.add(SourceImportPreview(id=token, owner=owner, expires_at=now + PREVIEW_SECONDS,
                               plan={"source": source, "actions": actions, "revision": state.market_revision,
                                     "retained": counts["unchanged"]}))
    db.commit()
    return {"preview_id": token, "rows": rows, "accounts": list(accounts.values()),
            "summary": {key: counts[key] for key in ("new", "update", "unchanged", "skipped", "needs_review")}}


def apply_import(db: Session, token: str, owner: str) -> dict:
    db.execute(text("BEGIN IMMEDIATE"))
    preview = db.get(SourceImportPreview, token)
    now = int(time())
    if preview is None or preview.owner != owner or preview.expires_at <= now:
        raise api_error(409, "source_import_expired", "导入预览已失效，请重新预览")
    if preview.result is not None:
        result = preview.result
        db.commit()
        return result
    plan = preview.plan
    actions = plan["actions"]
    if not actions:
        raise api_error(422, "source_import_nothing", "没有需要更新的项目")
    if len(actions) > MAX_APPLY_ROWS:
        raise api_error(422, "source_import_too_many", "一次最多应用 100 条变更，请减少选中项目")
    state = ImportState(db, {row["account_key"] for row in actions if "account_key" in row})
    if state.market_revision != plan["revision"] or any(state.baseline(row) != row["baseline"] for row in actions):
        raise _conflict()
    counts, stocks = _write_rows(db, state, plan["source"], actions)
    result = {"created": counts["created"], "updated": counts["updated"], "watch_added": counts["watch_added"],
              "retained": plan["retained"] + counts["rebound"], "stock_ids": list(stocks), "stocks": list(stocks.values())}
    preview.plan = {}
    preview.result = result
    preview.expires_at = now + RECEIPT_SECONDS
    db.commit()
    return result


def _available_name(names: set[str], base: str) -> str:
    name = base
    suffix = 2
    while name in names:
        name = f"{base} ({suffix})"
        suffix += 1
    names.add(name)
    return name


def _write_rows(db: Session, state: ImportState, source: str, actions: list[dict]):
    counts, stocks = Counter(), {}
    names = set(db.scalars(select(Account.name))) if any("account_key" in row for row in actions) else set()
    order = max((stock.sort_order or 0 for stock in state.stocks.values()), default=0)
    position_order: Counter[int] = Counter()
    for (account_id, _), position in state.positions.items():
        position_order[account_id] = max(position_order[account_id], position.sort_order or 0)
    for row in actions:
        stock, binding, account, position = state.objects(row)
        new_stock = stock is None
        if new_stock:
            order += 1
            stock = Stock(market=row["market"], symbol=row["symbol"], name=row["name"],
                          asset_type=row["asset_type"], sort_order=order)
            db.add(stock)
            db.flush()
            state.stocks[(stock.market, stock.symbol)] = stock
        stocks[stock.id] = {"id": stock.id, "symbol": stock.symbol, "market": stock.market, "name": stock.name}
        key = row.get("account_key")
        if not key:
            counts["watch_added"] += int(new_stock)
            continue
        if account is None:
            account = Account(name=_available_name(names, row["account_name"]))
            db.add(account)
            db.flush()
            binding = SourceImportBinding(key=key, account_id=account.id, source=source, as_of=row["as_of"], active=True)
            db.add(binding)
            state.bindings[key] = binding
            state.accounts[account.id] = account
        binding.active = True
        binding.as_of = row["as_of"]
        if row.get("binding_only"):
            counts["rebound"] += 1
            continue
        if position is None:
            position_order[account.id] += 1
            position = Position(account_id=account.id, stock_id=stock.id, trading_style="swing",
                                sort_order=position_order[account.id])
            db.add(position)
            counts["created"] += 1
        else:
            counts["updated"] += 1
        position.quantity = row["quantity"]
        position.cost_price = row["cost_price"]
    return counts, stocks
