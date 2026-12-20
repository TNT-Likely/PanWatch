"""Instance preferences and the effective scope of a market operation."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select, text, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.platform.markets.registry import get_registry, installed_markets
from src.platform.marketdata.fx_service import SUPPORTED_BASE_CURRENCIES as BASE_CURRENCIES
from src.platform.persistence.models import AppSettings

PREFERENCES_KEY = "markets.preferences.v1"


class MarketScopeError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class MarketScope:
    installed_ids: tuple[str, ...]
    enabled_ids: tuple[str, ...]
    disabled_ids: tuple[str, ...]
    unavailable_ids: tuple[str, ...]
    base_currency: str
    revision: str
    catalog_version: str
    state: str
    closed_revisions: tuple[tuple[str, str], ...] = ()

    def contains(self, market: str) -> bool:
        return market.upper() in self.enabled_ids

    def revisions_for(self, markets: Iterable[str]) -> dict[str, str] | None:
        """Capture revisions for these markets so a close followed by an open is detectable."""
        requested = set(markets)
        if requested.difference(self.enabled_ids):
            return None
        revisions = dict(self.closed_revisions)
        return {market: revisions.get(market, "") for market in sorted(requested)}


def _encode(selected: tuple[str, ...], base_currency: str, revision: str, closed_revisions=None) -> str:
    return json.dumps(
        {"schema": 1, "revision": revision, "selected": selected, "base_currency": base_currency,
         "closed_revisions": closed_revisions or {}},
        separators=(",", ":"),
    )


def _value(db: Session) -> str | None:
    return db.scalar(select(AppSettings.value).where(AppSettings.key == PREFERENCES_KEY))


def _defaults() -> tuple[str, ...]:
    return tuple(market.id for market in installed_markets() if market.default_enabled)


def _decode(value: str | None) -> tuple[tuple[str, ...], str, str, dict[str, str], bool]:
    if value is None:
        return _defaults(), "CNY", "uninitialized", {}, False
    try:
        payload = json.loads(value)
        selected, currency, revision = (payload[key] for key in ("selected", "base_currency", "revision"))
        closed_revisions = payload.get("closed_revisions", {})
        if (
            payload.get("schema") == 1
            and isinstance(selected, list)
            and selected
            and all(isinstance(item, str) and item.isascii() and item.isalnum() and item == item.upper()
                    and item != "ALL" for item in selected)
            and len(set(selected)) == len(selected)
            and currency in BASE_CURRENCIES
            and isinstance(revision, str) and revision
            and isinstance(closed_revisions, dict)
            and all(isinstance(token, str) and token for token in closed_revisions.values())
        ):
            return tuple(selected), currency, revision, closed_revisions, False
    except (TypeError, ValueError, KeyError):
        pass
    return (), "CNY", sha256(value.encode()).hexdigest(), {}, True


def _scope(value: str | None) -> MarketScope:
    installed = tuple(item.id for item in installed_markets())
    selected, currency, revision, closed_revisions, corrupt = _decode(value)
    enabled = tuple(item for item in installed if item in selected)
    return MarketScope(
        installed, enabled, tuple(item for item in installed if item not in selected),
        tuple(item for item in selected if item not in installed),
        currency, revision, get_registry().version, "ready" if enabled and not corrupt else "repair_required",
        tuple(closed_revisions.items()),
    )


def read_scope(db: Session) -> MarketScope:
    try:
        return _scope(_value(db))
    except OperationalError as exc:
        # Existing standalone test fixtures may load only the tables under test.
        # The app runs init_db and initialize_preferences before serving traffic.
        if "no such table: app_settings" in str(exc.orig):
            return _scope(None)
        raise MarketScopeError(503, "market_settings_unavailable", "市场设置暂不可读") from exc


def initialize_preferences(db: Session) -> MarketScope:
    initial = _defaults()
    if initial:
        db.execute(insert(AppSettings).values(
            key=PREFERENCES_KEY, value=_encode(initial, "CNY", uuid4().hex), description="Market preferences",
        ).on_conflict_do_nothing(index_elements=["key"]))
        db.commit()
    return read_scope(db)


def require_enabled(scope: MarketScope, market: str) -> str:
    code = market.strip().upper()
    if code not in scope.installed_ids:
        raise MarketScopeError(409, "market_unavailable", f"市场 {code} 不可用")
    if not scope.contains(code):
        raise MarketScopeError(409, "market_disabled", f"市场 {code} 已关闭")
    return code


def active_scope(db: Session | None = None) -> MarketScope:
    """Use the request's session when available, or a fresh session in jobs."""
    if isinstance(db, Session):
        return read_scope(db)
    from src.platform.persistence.database import SessionLocal

    with SessionLocal() as session:
        return read_scope(session)


def require_current_scope(db: Session, previous: MarketScope) -> MarketScope:
    """Compare under SQLite's writer lock, held until the caller commits."""
    if previous.revision != "uninitialized":
        db.execute(update(AppSettings).where(AppSettings.key == PREFERENCES_KEY).values(value=AppSettings.value))
    current = read_scope(db)
    if (current.revision, current.catalog_version) != (previous.revision, previous.catalog_version):
        raise MarketScopeError(409, "market_settings_conflict", "市场设置已更新，请重新执行")
    return current


def store_preferences(
    db: Session, *, revision: str, catalog_version: str, enabled_ids: list[str], base_currency: str,
) -> tuple[MarketScope, tuple[str, ...]]:
    """Update inside a short write transaction. The caller owns the commit."""
    db.execute(text("BEGIN IMMEDIATE"))
    raw = _value(db)
    previous = _scope(raw)
    if catalog_version != previous.catalog_version:
        raise MarketScopeError(409, "market_catalog_changed", "市场目录已更新")
    if revision != previous.revision:
        raise MarketScopeError(409, "market_settings_conflict", "市场设置已更新")
    if not enabled_ids:
        raise MarketScopeError(422, "market_selection_empty", "至少保留一个市场")
    if len(set(enabled_ids)) != len(enabled_ids):
        raise MarketScopeError(422, "market_duplicate", "存在重复市场")
    if set(enabled_ids).difference(previous.installed_ids):
        raise MarketScopeError(422, "market_unknown", "包含未安装的市场")
    if base_currency not in BASE_CURRENCIES:
        raise MarketScopeError(422, "base_currency_unsupported", "不支持该主货币")

    selected = tuple(code for code in previous.installed_ids if code in enabled_ids)
    if previous.enabled_ids == selected and previous.base_currency == base_currency:
        return previous, ()
    closed = tuple(code for code in previous.enabled_ids if code not in selected)
    next_revision = uuid4().hex
    closed_revisions = dict(previous.closed_revisions)
    closed_revisions.update(dict.fromkeys(closed, next_revision))
    next_value = _encode(selected + previous.unavailable_ids, base_currency, next_revision, closed_revisions)
    if raw is None:
        changed = db.execute(insert(AppSettings).values(
            key=PREFERENCES_KEY, value=next_value, description="Market preferences",
        ).on_conflict_do_nothing(index_elements=["key"])).rowcount
    else:
        changed = db.execute(update(AppSettings).where(
            AppSettings.key == PREFERENCES_KEY, AppSettings.value == raw,
        ).values(value=next_value)).rowcount
    if changed != 1:
        raise MarketScopeError(409, "market_settings_conflict", "市场设置已更新")
    return _scope(next_value), closed
