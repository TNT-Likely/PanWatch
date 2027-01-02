"""Count answers grounded in the current turn's successful list lookups."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pan_agent import ModelMessage, ToolResult
from pydantic import ValidationError


WATCHLIST_MARKETS = ("CN", "HK", "US")


def is_list_count_question(messages: list[ModelMessage]) -> bool:
    """Select explicit requests for both counts, never match the model's prose."""
    text = next((m.content for m in reversed(messages) if m.role == "user"), "")
    # Comparisons and compound research or write requests need the normal
    # assistant response, not just a pair of counts.
    if re.search(
        r"重合|重复|交集|占比|分析|建议|提醒|新增|删除|买入|卖出|"
        r"\b(overlap|intersection|common|percentage|analy[sz]e|analysis|alerts?|add|remove|buy|sell)\b",
        text, re.I,
    ):
        return False
    if "自选" in text and "持仓" in text:
        return bool(re.search(r"数量|总数|几[只支个笔条]|多少(?!钱|元|股|仓位)", text))
    return bool(
        re.search(r"\bwatch\s*lists?\b", text, re.I)
        and re.search(r"\b(portfolios?|holdings?|positions?)\b", text, re.I)
        and re.search(r"\b(counts?|how many|number of)\b", text, re.I)
    )


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


@dataclass
class ListCounts:
    language: str
    watchlists: dict[tuple[str, ...], str] = field(default_factory=dict)
    portfolio: str = ""

    def add_watchlist(self, data: dict, market: str | None = None) -> str:
        total = data.get("total")
        returned = data.get("count")
        if total is None and not data.get("truncated"):
            total = returned
        if not _is_count(total):
            return ""
        # Older records only preserved the filter in the invocation arguments.
        checked = data.get("checked_markets")
        if checked is None:
            market = str(data.get("market") or market or "").strip().upper()
            checked = [market] if market else WATCHLIST_MARKETS
        if not isinstance(checked, (list, tuple)) or not checked or any(m not in WATCHLIST_MARKETS for m in checked):
            return ""
        markets = tuple(m for m in WATCHLIST_MARKETS if m in checked)
        label = "/".join(markets)
        limited = data.get("truncated") and _is_count(returned)
        if self.language == "en-US":
            note = f" ({returned} returned)" if limited else ""
            fact = f"{label} watchlist: {total}{note}."
        else:
            note = f"（已返回 {returned} 只）" if limited else ""
            fact = f"{label} 自选：{total} 只{note}。"
        self.watchlists[markets] = fact
        return fact

    def add_portfolio(self, data: dict) -> str:
        real, paper = data.get("real_count"), data.get("paper_count")
        if not (_is_count(real) and _is_count(paper)):
            # Legacy positions contain only live accounts. Never infer an
            # empty paper portfolio from an empty positions array.
            if data.get("has_positions") is not False:
                return ""
            real = paper = 0
        self.portfolio = (
            f"Portfolio: {real} live positions, {paper} paper positions."
            if self.language == "en-US" else f"持仓：实盘 {real} 笔，模拟盘 {paper} 笔。"
        )
        return self.portfolio

    def unchecked(self) -> str:
        missing = [m for m in WATCHLIST_MARKETS if not any(m in group for group in self.watchlists)]
        label = "/".join(missing)
        if self.language == "en-US":
            if missing and not self.portfolio:
                return f"{label} and portfolio: unchecked." if self.watchlists else "Watchlist and portfolio: unchecked."
            if missing:
                return f"{label} watchlist: unchecked."
            return "" if self.portfolio else "Portfolio: unchecked."
        if missing and not self.portfolio:
            return f"{label} 自选和持仓：未检查。" if self.watchlists else "自选和持仓：未检查。"
        if missing:
            return f"{label} 自选：未检查。"
        return "" if self.portfolio else "持仓：未检查。"

    def answer(self) -> str:
        return " ".join(filter(None, [*self.watchlists.values(), self.portfolio, self.unchecked()]))


def count_answer(messages: list[ModelMessage], language: str) -> str:
    """Read only tool messages appended by PanAgent since the latest user turn."""
    counts = ListCounts(language)
    start = max(i for i, message in enumerate(messages) if message.role == "user")
    for message in messages[start + 1:]:
        if message.role != "tool" or message.name not in {"get_watchlist", "get_portfolio"}:
            continue
        try:
            result = ToolResult.model_validate_json(message.content)
        except ValidationError:
            continue
        if not result.ok:
            continue
        if message.name == "get_watchlist":
            counts.add_watchlist(result.data)
        else:
            counts.add_portfolio(result.data)
    return counts.answer()
