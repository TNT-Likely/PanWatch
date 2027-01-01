"""Portfolio imports and position writes shared with the MCP tools."""

from __future__ import annotations

import base64
import csv
import io
import json
import math
import re
from typing import Any

from sqlalchemy.orm import Session

from src.modules.portfolio.quantity import normalize_quantity, validate_position_quantity
from src.platform.marketdata.instruments import infer_asset_type
from src.platform.markets.resolver import resolve_symbol
from src.platform.markets.scope import MarketScopeError, read_scope, require_current_scope, require_enabled
from src.platform.persistence.models import AIModel, AIService, Account, Position, Stock

CSV_TEMPLATE = (
    "symbol,market,name,quantity,cost_price,account,trading_style\n"
    "600519,CN,贵州茅台,100,1520.00,默认账户,long\n"
    "00700,HK,腾讯控股,50,395.00,港股账户,swing\n"
    "AAPL,US,Apple,10,215.50,美股账户,swing\n"
)

_MAX_IMAGE_BYTES = 6 * 1024 * 1024
_DATA_URL_RE = re.compile(r"^data:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)
_STYLE_ALIASES = {"short": "short", "短线": "short", "swing": "swing", "波段": "swing", "long": "long", "长线": "long"}


class PositionImportError(ValueError):
    """Structured user-facing error raised during position import."""

    def __init__(self, message: str, *, code: str = "position_import_invalid", status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def normalize_import_symbol(raw_symbol: Any, raw_market: Any = None) -> tuple[str, str]:
    text = str(raw_symbol or "").strip().upper()
    if not text:
        raise PositionImportError("股票代码不能为空")

    try:
        matches = resolve_symbol(text, str(raw_market or "").strip() or None)
    except ValueError as exc:
        raise PositionImportError(f"代码或市场无效: {raw_symbol} / {raw_market or ''}") from exc
    if not matches:
        raise PositionImportError(f"无法识别代码市场: {raw_symbol}")
    if len(matches) != 1:
        raise PositionImportError(f"代码匹配多个市场，请指定市场: {raw_symbol}")
    match = matches[0]
    return match.symbol, match.market

def _pick(row: dict, *keys: str) -> Any:
    lowered = {str(k).strip().lower(): v for k, v in row.items()}
    for k in keys:
        val = row.get(k) if row.get(k) is not None else lowered.get(k.lower())
        if val is not None and str(val).strip() != "":
            return val
    return None


def _finite(value: Any, field: str) -> float:
    if isinstance(value, bool) or value in (None, ""):
        raise PositionImportError(f"{field} 必须是数字")
    cleaned = str(value).strip().replace(",", "").replace("¥", "").replace("￥", "").replace("$", "")
    try:
        num = float(cleaned)
    except (TypeError, ValueError) as exc:
        raise PositionImportError(f"{field} 必须是数字") from exc
    if not math.isfinite(num) or num < 0:
        raise PositionImportError(f"{field} 必须是非负有限数字")
    return num


def parse_trading_style(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    raw = str(value).strip()
    found = _STYLE_ALIASES.get(raw.lower()) or _STYLE_ALIASES.get(raw)
    if not found:
        raise PositionImportError("trading_style 仅支持 short/swing/long（或 短线/波段/长线）")
    return found


def write_position(
    db: Session, *, account_id: int, stock_id: int, quantity: float, cost_price: float,
    trading_style: str | None, invested_amount: float | None,
) -> tuple[Position, bool]:
    """Stage a holding without committing. Only new rows use the model's default style."""
    pos = db.query(Position).filter_by(account_id=account_id, stock_id=stock_id).first()
    created = pos is None
    if pos is None:
        pos = Position(account_id=account_id, stock_id=stock_id)
        db.add(pos)
    pos.quantity, pos.cost_price = quantity, cost_price
    if trading_style is not None:
        pos.trading_style = trading_style
    if invested_amount is not None:
        pos.invested_amount = invested_amount
    return pos, created


def parse_csv_positions(csv_text: str) -> list[dict]:
    cleaned = (csv_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        raise PositionImportError("请粘贴或上传包含持仓数据的 CSV 内容")
    lines = [ln for ln in cleaned.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise PositionImportError("CSV 至少需要包含表头行和一条持仓记录")
    first = lines[0]
    delimiter = "\t" if "\t" in first else (";" if first.count(";") > first.count(",") else ",")
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    rows = [
        {str(k).strip(): (str(v).strip() if v is not None else "") for k, v in raw.items() if k is not None}
        for raw in reader
        if raw and any(str(v or "").strip() for v in raw.values())
    ]
    if not rows:
        raise PositionImportError("未从 CSV 中解析出任何持仓行")
    if len(rows) > 100:
        raise PositionImportError("单次最多导入 100 条持仓")
    return rows


_VISION_SYSTEM_PROMPT = (
    "Extract brokerage portfolio holdings from screenshots into strict JSON. "
    "Return ONLY a JSON array of objects, with no markdown prose. Each object must use keys: "
    '"symbol" (ticker/code string), "market" ("CN"|"HK"|"US"), "name" (stock/ETF name), '
    '"quantity" (positive number), "cost_price" (non-negative number, fallback to current price if absent), '
    '"account" (optional broker/account name). Ignore cash, summary, and unreadable rows. Return [] if none.'
)


async def _call_vision_model(db: Session, image_data_url: str, model_id: int | None = None) -> str:
    """Invoke the configured AI vision model. Tests may patch this function."""
    from src.platform.ai.ai_failover import get_configured_failover_client

    if not db.query(AIModel.id).join(AIService, AIService.id == AIModel.service_id).first():
        raise PositionImportError(
            "尚未配置 AI 模型，请先在设置中配置支持视觉识别的模型，或切换到 CSV 导入。",
            code="ai_model_not_configured",
            status_code=400,
        )
    client = get_configured_failover_client(db, model_id)
    messages = [
        {"role": "system", "content": _VISION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Extract all stock/ETF holdings from this brokerage screenshot as a JSON array."},
                {"type": "image_url", "image_url": {"url": image_data_url}},
            ],
        },
    ]
    return await client.chat_multi(messages, temperature=0.1)


def _extract_json_array(raw_text: str) -> list[dict]:
    text = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1 or end < start:
        raise PositionImportError("视觉模型未返回可解析的持仓清单，请换清晰截图或使用 CSV 导入")
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise PositionImportError("视觉模型返回的持仓 JSON 格式无效，请重试或改用 CSV 导入") from exc
    if not isinstance(parsed, list):
        raise PositionImportError("视觉模型返回的持仓格式无效")
    return [row for row in parsed if isinstance(row, dict)]


async def extract_positions_from_screenshot(
    db: Session, image_data_url: str, *, model_id: int | None = None
) -> list[dict]:
    match = _DATA_URL_RE.match((image_data_url or "").strip())
    if not match:
        raise PositionImportError("仅支持 PNG / JPEG / WEBP 图片上传")
    mime, b64_data = match.group(1).lower(), match.group(2)
    try:
        raw_bytes = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        raise PositionImportError("图片数据编码无效") from exc
    if not raw_bytes or len(raw_bytes) > _MAX_IMAGE_BYTES:
        raise PositionImportError("截图大小必须在 6 MB 以内")

    normalized_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
    rows = _extract_json_array(await _call_vision_model(db, normalized_url, model_id=model_id))
    if not rows:
        raise PositionImportError("未在截图中识别到有效持仓，请确认截图包含代码、数量与成本价")
    return rows[:100]


def preview_or_apply_positions(
    db: Session,
    rows: list[dict],
    *,
    default_account_id: int | None = None,
    default_account_name: str | None = None,
    create_missing_accounts: bool = True,
    dry_run: bool = True,
) -> dict:
    if not isinstance(rows, list) or not rows:
        raise PositionImportError("positions 不能为空")
    if len(rows) > 100:
        raise PositionImportError("单次最多导入 100 条持仓")

    scope = read_scope(db)
    all_accounts = db.query(Account).order_by(Account.id.asc()).all()
    acc_by_id, acc_by_name = {a.id: a for a in all_accounts}, {a.name: a for a in all_accounts}
    if default_account_id is not None and default_account_id not in acc_by_id:
        raise PositionImportError(f"默认账户 #{default_account_id} 不存在")
    def_acc_name = str(default_account_name or "").strip() or None

    stocks_by_key = {(s.market, s.symbol): s for s in db.query(Stock).all()}
    existing_pos = {(p.account_id, p.stock_id): p for p in db.query(Position).all()}
    parsed, errors, new_accs, new_stocks, seen = [], [], [], [], set()

    for idx, raw in enumerate(rows, start=1):
        if not isinstance(raw, dict):
            errors.append({"row": idx, "error": "条目必须是对象"})
            continue
        try:
            symbol, market = normalize_import_symbol(
                _pick(raw, "symbol", "code", "ticker", "代码", "股票代码", "证券代码"),
                _pick(raw, "market", "市场"),
            )
            require_enabled(scope, market)
            match, = resolve_symbol(symbol, market)
            raw_currency = _pick(raw, "currency", "币种")
            if raw_currency and str(raw_currency).strip().upper() != match.currency:
                raise PositionImportError(f"币种与标的原币 {match.currency} 不一致")
            qty_raw = _pick(raw, "quantity", "shares", "qty", "数量", "持仓", "持仓数量", "股数")
            if isinstance(qty_raw, bool) or qty_raw in (None, ""):
                raise PositionImportError("quantity 必须是大于 0 的数字")
            qty = validate_position_quantity(str(qty_raw).replace(",", "").strip())
            cost = _finite(_pick(raw, "cost_price", "cost", "avg_cost", "成本", "成本价", "持仓成本"), "cost_price")
            sname = str(_pick(raw, "stock_name", "name", "名称", "股票名称", "证券名称") or "").strip()
            trading_style = parse_trading_style(_pick(raw, "trading_style", "风格", "style"))
            inv_raw = _pick(raw, "invested_amount", "投入金额")
            invested = _finite(inv_raw, "invested_amount") if inv_raw is not None else None

            row_acc_id = _pick(raw, "account_id")
            row_acc_name = str(_pick(raw, "account_name", "account", "账户", "券商") or "").strip() or None
            aid: int | None = None
            if row_acc_id is not None:
                aid = int(row_acc_id)
                if aid not in acc_by_id:
                    raise PositionImportError(f"账户 #{aid} 不存在")
                aname = acc_by_id[aid].name
            elif row_acc_name or def_acc_name:
                target_name = row_acc_name or def_acc_name or "默认账户"
                if target_name in acc_by_name:
                    aid, aname = acc_by_name[target_name].id, target_name
                elif create_missing_accounts:
                    aname = target_name
                    if target_name not in new_accs:
                        new_accs.append(target_name)
                else:
                    raise PositionImportError(f"账户不存在且未允许自动创建: {target_name}")
            elif default_account_id is not None:
                aid, aname = default_account_id, acc_by_id[default_account_id].name
            elif len(acc_by_id) == 1:
                only = next(iter(acc_by_id.values()))
                aid, aname = only.id, only.name
            elif create_missing_accounts and not acc_by_id:
                aname = "默认账户"
                if aname not in new_accs:
                    new_accs.append(aname)
            else:
                raise PositionImportError("缺少账户信息（请指定目标账户或账户列）")

            if (aname, market, symbol) in seen:
                raise PositionImportError(f"批次内重复持仓: {aname} / {market}:{symbol}")
            seen.add((aname, market, symbol))
            stock = stocks_by_key.get((market, symbol))
            if stock is None and f"{market}:{symbol}" not in new_stocks:
                new_stocks.append(f"{market}:{symbol}")
            ex = existing_pos.get((aid, stock.id)) if aid is not None and stock is not None else None
            # The Web client resubmits preview rows. Keep an omitted style out of
            # the write payload so it cannot undo an edit made after preview.
            parsed.append({
                "row": idx, "action": "update" if ex else "create", "account_id": aid, "account_name": aname,
                "symbol": symbol, "market": market, "stock_name": sname or (stock.name if stock else symbol),
                "quantity": normalize_quantity(qty), "cost_price": cost, "invested_amount": invested,
                **({"trading_style": trading_style} if trading_style is not None else {}),
                "previous_quantity": normalize_quantity(ex.quantity) if ex else None,
                "previous_cost_price": float(ex.cost_price) if ex else None,
                "previous_trading_style": ex.trading_style if ex else None,
            })
        except (PositionImportError, MarketScopeError, ValueError) as exc:
            errors.append({"row": idx, "error": str(exc), "error_code": getattr(exc, "code", "position_import_invalid")})

    to_create = sum(1 for i in parsed if i["action"] == "create")
    if dry_run:
        return {
            "dry_run": True,
            "summary": {
                "total_rows": len(rows), "to_create": to_create, "to_update": len(parsed) - to_create,
                "error_count": len(errors), "accounts_to_create": new_accs,
                "stocks_to_create": new_stocks, "preserves_unspecified_holdings": True,
            },
            "items": parsed,
            "errors": errors,
        }
    if errors:
        raise PositionImportError(f"批量导入已中止（未写入任何数据）：存在 {len(errors)} 条错误，首条在第 {errors[0]['row']} 行：{errors[0]['error']}")

    created_n = updated_n = 0
    require_current_scope(db, scope)
    try:
        for item in parsed:
            acc = acc_by_name.get(item["account_name"])
            if acc is None:
                acc = Account(name=item["account_name"], available_funds=0.0, enabled=True)
                db.add(acc)
                db.flush()
                acc_by_name[acc.name] = acc_by_id[acc.id] = acc
            stock = stocks_by_key.get((item["market"], item["symbol"]))
            if stock is None:
                stock = Stock(
                    symbol=item["symbol"], name=item["stock_name"] or item["symbol"], market=item["market"],
                    asset_type=infer_asset_type(item["stock_name"] or item["symbol"], None), sort_order=len(stocks_by_key) + 1,
                )
                db.add(stock)
                db.flush()
                stocks_by_key[(stock.market, stock.symbol)] = stock
            _, created = write_position(
                db, account_id=acc.id, stock_id=stock.id, quantity=float(item["quantity"]),
                cost_price=item["cost_price"], trading_style=item.get("trading_style"), invested_amount=item["invested_amount"],
            )
            if created:
                created_n += 1
            else:
                updated_n += 1
        db.commit()
    except Exception as exc:
        db.rollback()
        raise PositionImportError(f"批量导入事务失败，已回滚：{exc}", status_code=500) from exc
    return {"dry_run": False, "created": created_n, "updated": updated_n, "accounts_created": new_accs, "stocks_created": new_stocks}
