"""Portfolio read-model use cases shared by HTTP and assistant callers."""

from __future__ import annotations

from dataclasses import dataclass

from src.platform.persistence.models import Position, Stock

from .quantity import format_quantity
from .repository import PortfolioRepository


@dataclass(frozen=True)
class AssistantPortfolio:
    summary: str
    real_positions: list[tuple[Position, Stock]]
    paper_count: int


class PortfolioService:
    def __init__(self, repository: PortfolioRepository) -> None:
        self._repository = repository

    def build_assistant_summary(self) -> str:
        return self.build_assistant_snapshot().summary

    def build_assistant_snapshot(self) -> AssistantPortfolio:
        """Use the same enabled accounts and markets for text, rows and counts."""
        real_positions = self._repository.list_real_positions_with_stocks()
        sections: list[str] = []
        real_lines = [
            f"- {stock.name}({stock.market}:{stock.symbol}) {format_quantity(position.quantity)}股 "
            f"成本{position.cost_price} 风格{position.trading_style or '波段'}"
            for position, stock in real_positions
        ]
        if real_lines:
            sections.append("实盘持仓：\n" + "\n".join(real_lines))

        paper_lines: list[str] = []
        for position in self._repository.list_open_paper_positions():
            pnl = f" 浮盈{position.unrealized_pnl:.1f}" if position.unrealized_pnl else ""
            stop = f" 止损{position.stop_loss}" if position.stop_loss else ""
            target = f" 目标{position.target_price}" if position.target_price else ""
            paper_lines.append(
                f"- {position.stock_name or position.stock_symbol}({position.stock_market}:{position.stock_symbol}) "
                f"{position.quantity}股 入场价{position.entry_price}{stop}{target}{pnl}"
            )
        if paper_lines:
            sections.append("模拟盘持仓：\n" + "\n".join(paper_lines))
        return AssistantPortfolio("\n\n".join(sections), real_positions, len(paper_lines))

