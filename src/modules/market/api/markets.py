"""Installed market directory and instance-level settings."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import func
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.modules.market.alert_delivery import suppress_closed_markets
from src.platform.markets.registry import get_registry, installed_markets
from src.platform.markets.scope import (
    BASE_CURRENCIES, MarketScope, MarketScopeError, read_scope, store_preferences,
)
from src.platform.persistence.database import get_db
from src.platform.persistence.models import Account, PaperTradingPosition, Position, PriceAlertRule, Stock

router = APIRouter()


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: StrictStr
    catalog_version: StrictStr
    enabled_ids: list[StrictStr] = Field(max_length=100)
    base_currency: StrictStr


def _identity(scope: MarketScope) -> dict:
    return {"revision": scope.revision, "catalog_version": scope.catalog_version, "base_currency": scope.base_currency}


def _market_item(market) -> dict:
    features = {}
    for name, supported in {
        "search": market.sources.get("catalog"),
        "quote": market.sources.get("quote"),
        "kline": market.sources.get("kline"),
        "intraday_alert": market.calendar and market.sources.get("quote"),
        "paper_trading": market.paper,
    }.items():
        features[name] = {"state": "available"} if supported else {"state": "unsupported"}
    return {
        "id": market.id, "names": market.names, "currency": market.currency,
        "timezone": market.timezone, "asset_types": list(market.asset_types),
        "examples": [sample.symbol for sample in market.samples], "features": features,
    }


@router.get("")
def market_catalog(db: Session = Depends(get_db)):
    scope = read_scope(db)
    return {
        **_identity(scope), "state": scope.state, "disabled_ids": scope.disabled_ids,
        "markets": [_market_item(m) for m in installed_markets() if scope.contains(m.id)],
    }


def _settings_projection(db: Session, scope: MarketScope) -> dict:
    positions = dict(db.query(Stock.market, func.count(Position.id))
                     .join(Position, Position.stock_id == Stock.id)
                     .join(Account, Account.id == Position.account_id)
                     .filter(Account.enabled.is_(True)).group_by(Stock.market).all())
    alerts = dict(db.query(Stock.market, func.count(PriceAlertRule.id))
                  .join(PriceAlertRule, PriceAlertRule.stock_id == Stock.id)
                  .filter(PriceAlertRule.enabled.is_(True)).group_by(Stock.market).all())
    paper = dict(db.query(PaperTradingPosition.stock_market, func.count(PaperTradingPosition.id))
                 .filter(PaperTradingPosition.status == "open").group_by(PaperTradingPosition.stock_market).all())
    return {
        **_identity(scope), "state": scope.state,
        "enabled_ids": scope.enabled_ids, "base_currency_options": BASE_CURRENCIES,
        "unavailable_ids": scope.unavailable_ids,
        "definition_errors": list(get_registry().errors),
        "markets": [
            {**_market_item(m), "position_count": positions.get(m.id, 0),
             "enabled_alert_count": alerts.get(m.id, 0), "paper_position_count": paper.get(m.id, 0)}
            for m in installed_markets()
        ],
    }


@router.get("/settings")
def get_market_settings(db: Session = Depends(get_db)):
    return _settings_projection(db, read_scope(db))


@router.put("/settings")
def put_market_settings(body: SettingsUpdate, db: Session = Depends(get_db)):
    try:
        scope, closed = store_preferences(db, **body.model_dump())
        suppress_closed_markets(db, closed)
        response = _settings_projection(db, scope)
        db.commit()
        return response
    except OperationalError as exc:
        db.rollback()
        raise MarketScopeError(503, "market_settings_unavailable", "市场设置暂不可写") from exc
    except Exception:
        db.rollback()
        raise
