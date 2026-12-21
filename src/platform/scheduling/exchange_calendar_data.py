"""Published annual exchange closures and settlement exceptions."""

import logging
from collections.abc import Mapping
from datetime import date, time
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from yaml import YAMLError

from src.platform.markets.registry import get_market, installed_markets, load_yaml

logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[1] / "markets" / "calendars"


class CalendarData(NamedTuple):
    holidays: frozenset[date]
    early_closes: Mapping[date, time]
    non_settlement_days: frozenset[date]
    has_settlement_calendar: bool


@lru_cache(maxsize=64)
def _load(calendar_id: str, year: int) -> CalendarData | None:
    path = _ROOT / calendar_id / f"{year}.yaml"
    try:
        if not path.resolve().is_relative_to(_ROOT.resolve()):
            raise ValueError("calendar must be inside its root")
        data = load_yaml(path)
        if not data.get("source") or "holidays" not in data or set(data) - {
            "source", "holidays", "early_closes", "non_settlement_days", "settlement_source",
        }:
            raise ValueError("calendar fields missing or invalid")

        def parse_day(raw):
            day = date.fromisoformat(str(raw))
            if day.year != year:
                raise ValueError(f"day belongs to another year: {day}")
            return day

        holidays = frozenset(parse_day(day) for day in data["holidays"])
        closes = {parse_day(day): time.fromisoformat(close) for day, close in data.get("early_closes", {}).items()}
        if any(day in holidays or day.weekday() >= 5 or close.tzinfo for day, close in closes.items()):
            raise ValueError("early close must be on an open day at a local time")
        non_settlement_days = frozenset(parse_day(day) for day in data.get("non_settlement_days", ()))
        return CalendarData(holidays, closes, non_settlement_days, bool(data.get("settlement_source")))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError, YAMLError) as exc:
        logger.warning("Invalid exchange calendar %s/%s: %s", calendar_id, year, exc)
        return None


def annual_calendar(market: str, year: int) -> CalendarData | None:
    definition = get_market(market)
    return _load(definition.calendar.id, year) if definition and definition.calendar else None


def covered_years(market: str) -> list[int]:
    definition = get_market(market)
    if not definition or not definition.calendar:
        return []
    return sorted(
        int(path.stem) for path in (_ROOT / definition.calendar.id).glob("????.yaml")
        if path.stem.isdecimal() and annual_calendar(market, int(path.stem)) is not None
    )


def early_close(market: str, day: date) -> time | None:
    annual = annual_calendar(market, day.year)
    return annual.early_closes.get(day) if annual else None


class EarlyCloses(Mapping):
    """Compatibility view for scheduler code that iterates all special closes."""

    def __getitem__(self, key):
        market, day = key
        close = early_close(market, day)
        if close is None:
            raise KeyError(key)
        return close

    def __iter__(self):
        for market in installed_markets():
            for year in covered_years(market.id):
                for day in annual_calendar(market.id, year).early_closes:
                    yield market.id, day

    def __len__(self):
        return sum(1 for _ in self)


EARLY_CLOSES = EarlyCloses()
