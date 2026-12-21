"""Portfolio persistence queries used by module services."""

from __future__ import annotations

from sqlalchemy.orm import Session
from src.platform.markets.scope import read_scope

# 表由共享持久化平台注册；组合 repository 直接使用它们，避免模块内保留
# 一个不承载任何领域行为的 ``portfolio.models`` re-export 文件。
from src.platform.persistence.models import Account, PaperTradingPosition, Position, Stock


def position_query(session: Session, account_id: int | None = None):
    query = (
        session.query(Position, Stock)
        .join(Stock, Position.stock_id == Stock.id)
        .join(Account, Position.account_id == Account.id)
        .filter(Account.enabled.is_(True))
    )
    if account_id is not None:
        query = query.filter(Account.id == account_id)
    return query


class PortfolioRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list_real_positions_with_stocks(self) -> list[tuple[Position, Stock]]:
        scope = read_scope(self._session)
        return (
            position_query(self._session)
            .filter(Stock.market.in_(scope.enabled_ids))
            .order_by(Stock.sort_order.asc(), Position.id.asc())
            .all()
        )

    def list_open_paper_positions(self) -> list[PaperTradingPosition]:
        scope = read_scope(self._session)
        return (
            self._session.query(PaperTradingPosition)
            .filter(PaperTradingPosition.status == "open", PaperTradingPosition.stock_market.in_(scope.enabled_ids))
            .all()
        )
