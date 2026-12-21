from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import Enum
from zoneinfo import ZoneInfo

from src.platform.markets.registry import get_market, installed_markets


class MarketCode(str, Enum):
    CN = "CN"  # A股
    HK = "HK"  # 港股
    US = "US"  # 美股

    @classmethod
    def _missing_(cls, value):
        definition = get_market(value) if isinstance(value, str) else None
        if definition is None:
            return None
        if definition.id in cls.__members__:
            return cls.__members__[definition.id]
        code = str.__new__(cls, definition.id)
        code._name_ = definition.id
        code._value_ = definition.id
        return code


@dataclass
class TradingSession:
    """一个交易时段"""
    start: time
    end: time


@dataclass
class MarketDef:
    """市场定义"""
    code: MarketCode
    name: str
    timezone: str
    sessions: list[TradingSession]
    symbol_pattern: str  # 正则，用于校验股票代码格式

    def get_tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def is_trading_time(self, dt: datetime | None = None) -> bool:
        """判断给定时间是否在交易时段内"""
        from src.platform.scheduling.trading_calendar import market_status
        return market_status(self.code, dt) == "trading"


class MarketDefinitions(Mapping[MarketCode, MarketDef]):
    """Compatibility view of the current registry for calendar callers."""

    def __getitem__(self, code: MarketCode | str) -> MarketDef:
        definition = get_market(code)
        if definition is None:
            raise KeyError(code)
        return MarketDef(
            code=MarketCode(definition.id),
            name=definition.names["zh-CN"],
            timezone=definition.timezone,
            sessions=[TradingSession(start, end) for start, end in definition.calendar.sessions] if definition.calendar else [],
            symbol_pattern=(rf"^[0-9]{{{definition.symbol.width}}}$"
                            if definition.symbol.normalizer == "digits" else r"^[A-Z][A-Z0-9.\-]*$"),
        )

    def __iter__(self) -> Iterator[MarketCode]:
        return (MarketCode(definition.id) for definition in installed_markets())

    def __len__(self) -> int:
        return len(installed_markets())


MARKETS: Mapping[MarketCode, MarketDef] = MarketDefinitions()


@dataclass
class StockData:
    """标准化行情数据"""
    symbol: str
    name: str
    market: MarketCode
    current_price: float
    change_pct: float       # 涨跌幅 %
    change_amount: float    # 涨跌额
    volume: float           # 成交量（手）
    turnover: float         # 成交额（元）
    open_price: float
    high_price: float
    low_price: float
    prev_close: float
    timestamp: datetime = field(default_factory=datetime.now)
    quote_date: date | None = None
    source_timestamp: datetime | None = None
    source: str = ""


@dataclass
class IndexData:
    """大盘指数数据"""
    symbol: str
    name: str
    market: MarketCode
    current_price: float
    change_pct: float
    change_amount: float
    volume: float
    turnover: float
    timestamp: datetime = field(default_factory=datetime.now)
    quote_date: date | None = None
    source_timestamp: datetime | None = None
