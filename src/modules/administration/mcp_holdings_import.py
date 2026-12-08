"""MCP batch import for live holdings."""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.modules.administration.mcp_holdings import (
    _MARKET_PROP, _SYMBOL_PROP, McpToolError, _clean_name, _position_payload,
    _positive_int, _tool, normalize_instrument,
)
from src.modules.administration.mcp_holdings_write import (
    _apply_position_fields, _bool, _ensure_stock, _next_sort_order, _optional_name,
    _parse_price, _parse_quantity, _parse_style, _positions_by_key,
    _refuse_paper_mutation, _resolve_live_account,
)
from src.platform.persistence.models import Account, Position


# English keys plus column names commonly present on a 国泰海通 export.
_ROW_KEYS = {
    "symbol": ("symbol", "code", "证券代码", "股票代码", "代码"),
    "name": ("name", "证券名称", "股票名称", "名称"),
    "market": ("market", "市场", "交易市场", "交易所"),
    "cost_price": ("cost_price", "cost", "成本价", "参考成本价", "摊薄成本价", "成本"),
    "quantity": ("quantity", "qty", "持仓数量", "证券数量", "股份余额", "数量", "持仓"),
    "account": ("account", "account_name", "账户", "账户名称"),
    "invested_amount": ("invested_amount", "投入资金", "投入金额"),
    "trading_style": ("trading_style", "交易风格", "风格"),
}



_POSITION_ITEM = {
    "type": "object",
    "description": "一条持仓。字段可用英文，也可直接用券商导出列名（证券代码、证券名称、市场、成本价、持仓数量、账户）",
    "properties": {
        "symbol": _SYMBOL_PROP,
        "name": {"type": "string", "description": "证券名称。新建标的时必填"},
        "market": _MARKET_PROP,
        "cost_price": {"type": "number", "description": "成本价，非负"},
        "quantity": {"type": "number", "description": "持仓数量，最多 8 位小数的正数"},
        "account": {"type": "string", "description": "可选。该行所属实盘账户名；省略时用顶层 account"},
        "invested_amount": {"type": "number", "description": "可选投入金额"},
        "trading_style": {
            "type": "string",
            "enum": ["short", "swing", "long"],
            "description": "可选。short 短线 / swing 波段 / long 长线",
        },
    },
    "required": ["symbol", "cost_price", "quantity"],
}


def _row_get(row: dict, field: str):
    for key in _ROW_KEYS[field]:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def _parse_import_row(row: dict, index: int, default_name: str | None, default_id: int | None) -> dict:
    if not isinstance(row, dict):
        raise McpToolError(f"第 {index} 行不是对象")
    symbol, market = normalize_instrument(_row_get(row, "symbol"), _row_get(row, "market"))
    row_account = _row_get(row, "account")
    if row_account not in (None, ""):
        account_name = _clean_name(row_account, "account")
        account_id = None
    else:
        account_name = default_name
        account_id = default_id
    if not account_name and account_id is None:
        raise McpToolError(f"第 {index} 行缺少 account")
    invested = _row_get(row, "invested_amount")
    return {
        "account_name": account_name,
        "account_id": account_id,
        "symbol": symbol,
        "market": market,
        "name": _optional_name(_row_get(row, "name")),
        "cost_price": _parse_price(_row_get(row, "cost_price"), "cost_price"),
        "quantity": _parse_quantity(_row_get(row, "quantity")),
        "invested_amount": None if invested in (None, "") else _parse_price(invested, "invested_amount"),
        "trading_style": _parse_style(_row_get(row, "trading_style"), None),
    }


def import_positions(db: Session, args: dict) -> dict:
    _refuse_paper_mutation(args)
    rows = args.get("positions")
    if not isinstance(rows, list):
        raise McpToolError("positions 必须是数组")
    preview = _bool(args.get("preview"), False)
    remove_missing = _bool(args.get("remove_missing"), False)
    create_missing = _bool(args.get("create_account"), True)
    if remove_missing and not rows:
        raise McpToolError("remove_missing 为 true 时 positions 不能为空")
    default_name = args.get("account") or args.get("account_name")
    default_name = _clean_name(default_name, "account") if default_name not in (None, "") else None
    default_id = args.get("account_id")
    default_id = _positive_int(default_id, "account_id") if default_id not in (None, "") else None

    parsed = [
        _parse_import_row(row, index, default_name, default_id)
        for index, row in enumerate(rows, start=1)
    ]
    seen: set[tuple] = set()
    for item in parsed:
        identity = (item["account_id"], item["account_name"], item["market"], item["symbol"])
        if identity in seen:
            label = item["account_name"] or f"id={item['account_id']}"
            raise McpToolError(f"重复持仓: {label} {item['market']}:{item['symbol']}")
        seen.add(identity)
    if not parsed:
        return {
            "_summary": "没有可导入的持仓，未创建账户，也未删除任何持仓。",
            "preview": preview,
            "remove_missing": False,
            "accounts": [],
        }

    summaries = []
    try:
        # Resolve every (account_id, account name) reference first, then group
        # by the real account. The same account can be named by id at the top
        # level and by name in a row; grouping on the raw reference would treat
        # it as two batches, and remove_missing on one batch would delete the
        # rows the other batch just wrote.
        resolved: dict[tuple, Account] = {}
        for item in parsed:
            ref = (item["account_id"], item["account_name"])
            if ref not in resolved:
                resolved[ref] = _resolve_live_account(
                    db,
                    name=item["account_name"],
                    account_id=item["account_id"],
                    create=create_missing,
                )
        grouped: dict[int, list[dict]] = {}
        accounts: dict[int, Account] = {}
        for item in parsed:
            account = resolved[(item["account_id"], item["account_name"])]
            accounts[account.id] = account
            rows_for_account = grouped.setdefault(account.id, [])
            match = (item["market"], item["symbol"])
            if any((other["market"], other["symbol"]) == match for other in rows_for_account):
                raise McpToolError(f"重复持仓: {account.name} {match[0]}:{match[1]}")
            rows_for_account.append(item)
        for account_id, items in grouped.items():
            account = accounts[account_id]
            existing = _positions_by_key(db, account)
            desired = {(item["market"], item["symbol"]) for item in items}
            created = updated = deleted = 0
            results = []
            for item in items:
                match = (item["market"], item["symbol"])
                position = existing.get(match)
                creating = position is None
                if creating:
                    stock = _ensure_stock(
                        db, market=item["market"], symbol=item["symbol"], name=item["name"]
                    )
                    position = Position(
                        account_id=account.id,
                        stock_id=stock.id,
                        sort_order=_next_sort_order(db, account.id),
                    )
                    db.add(position)
                    created += 1
                else:
                    if item["name"] and position.stock is not None:
                        position.stock.name = item["name"]
                    updated += 1
                _apply_position_fields(
                    position,
                    cost_price=item["cost_price"],
                    quantity=item["quantity"],
                    invested=item["invested_amount"],
                    style=item["trading_style"],
                    creating=creating,
                )
                db.flush()
                payload = _position_payload(position)
                payload["action"] = "created" if creating else "updated"
                results.append(payload)
            if remove_missing:
                for match, position in existing.items():
                    if match not in desired:
                        db.delete(position)
                        deleted += 1
            summaries.append(
                {
                    "account_id": account.id,
                    "account": account.name,
                    "kind": "live",
                    "created": created,
                    "updated": updated,
                    "deleted": deleted,
                    "positions": results,
                }
            )
        if preview:
            db.rollback()
        else:
            db.commit()
    except McpToolError:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise McpToolError("持仓写入冲突，已回滚") from None

    created_total = sum(item["created"] for item in summaries)
    updated_total = sum(item["updated"] for item in summaries)
    deleted_total = sum(item["deleted"] for item in summaries)
    summary = (
        f"{'导入预览' if preview else '已导入实盘持仓'}：新增 {created_total}，更新 {updated_total}，删除 {deleted_total}。"
        + (" 未开启 remove_missing，未提交的持仓仍保留。" if not remove_missing else "")
    )
    return {"_summary": summary, "preview": preview, "remove_missing": remove_missing, "accounts": summaries}


TOOLS = [
    _tool(
        "import_positions",
        "把持仓批量写入实盘账户。按账户 + 市场 + 代码幂等：已有则更新成本和数量，没有则创建。"
        "remove_missing 默认 false，不会删除本次未提交的持仓。不会登录券商，也不会下单。",
        {
            "account": {"type": "string", "description": "默认实盘账户名。行内 account 优先"},
            "account_id": {"type": "integer", "description": "默认实盘账户 id。与 account 同时给出时必须指向同一账户"},
            "create_account": {
                "type": "boolean",
                "default": True,
                "description": "账户不存在时是否按名称创建。默认 true",
            },
            "remove_missing": {
                "type": "boolean",
                "default": False,
                "description": "为 true 时，删除该账户中没有出现在本次 positions 里的持仓。默认 false",
            },
            "preview": {"type": "boolean", "default": False, "description": "预览导入结果，不保存任何更改"},
            "positions": {"type": "array", "items": _POSITION_ITEM},
        },
        ["positions"],
    ),
]

HANDLERS = {"import_positions": import_positions}
