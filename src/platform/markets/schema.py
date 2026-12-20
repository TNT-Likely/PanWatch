"""Declarative market definitions. Providers execute only registered protocols."""

from __future__ import annotations

import re
from datetime import time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

MarketId = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9]{1,11}$")]
Code = Annotated[str, Field(pattern=r"^[A-Za-z0-9.\-]{1,24}$")]
Token = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,31}$")]
AssetType = Literal["stock", "etf"]


class DefinitionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SymbolRules(DefinitionModel):
    normalizer: Literal["digits", "ticker"]
    width: int | None = Field(default=None, ge=1, le=12)
    pad: bool = True
    prefixes: tuple[Token, ...] = ()
    suffixes: tuple[Annotated[str, Field(pattern=r"^\.[A-Z0-9]{1,6}$")], ...] = ()

    @model_validator(mode="after")
    def validate_width(self) -> SymbolRules:
        if (self.width is None) == (self.normalizer == "digits"):
            raise ValueError("width is required only for the digits normalizer")
        return self


class Sample(DefinitionModel):
    input: str
    symbol: Code
    asset_type: AssetType = "stock"


class Calendar(DefinitionModel):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_\-]{0,31}$")]
    sessions: tuple[tuple[time, time], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_sessions(self) -> Calendar:
        prev = time.min
        for starts, ends in self.sessions:
            if starts.tzinfo or ends.tzinfo or starts < prev or starts >= ends:
                raise ValueError("sessions must be ordered non-overlapping local intervals")
            prev = ends
        return self


class Index(DefinitionModel):
    symbol: Code
    names: dict[str, str]
    vendor_symbols: dict[Literal["tencent", "eastmoney"], Code]
    response_symbol: Code | None = None
    show_on_home: bool = True


class Paper(DefinitionModel):
    policy: Literal["cn_equity", "hk_cash", "us_cash"]
    default_allocation: float = Field(ge=0, le=1)


class Source(DefinitionModel):
    provider: Token
    options: dict = Field(default_factory=dict)


class CatalogOptions(DefinitionModel):
    fs: Annotated[str, Field(pattern=r"^(?:(?:m:\d+(?:\+t:\d+)?|b:MK\d+),)*(?:m:\d+(?:\+t:\d+)?|b:MK\d+)$", max_length=256)]
    search_classes: tuple[Token, ...] = ()
    search_labels: tuple[str, ...] = ()
    asset_type: AssetType | None = None
    fallback: Literal["akshare", "sina_etf"] | None = None


class TencentOptions(DefinitionModel):
    prefix: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,6}$")] | None = None
    layout: Literal["cn_equity", "hk_equity", "us_equity"] | None = None


def validate_source(market: str, datatype: str, source: Source) -> None:
    if datatype == "catalog":
        if source.provider != "eastmoney":
            raise ValueError("unsupported catalog provider")
        options = CatalogOptions.model_validate(source.options)
        if options.fallback and market != "CN":
            raise ValueError("catalog fallback only supports CN")
        return

    from marketdata.registry import VENDOR_CLASSES_BY_TYPE

    vendor = VENDOR_CLASSES_BY_TYPE.get(datatype, {}).get(source.provider)
    if vendor is None:
        raise ValueError(f"unregistered source {datatype}/{source.provider}")
    if source.provider == "tencent" and datatype in {"quote", "kline"}:
        options = TencentOptions.model_validate(source.options)
        if market not in vendor.supports_markets and (
            not options.prefix or (datatype == "quote" and not options.layout)
        ):
            raise ValueError(f"{datatype}/tencent requires protocol options for this market")
    elif source.options or (vendor.supports_markets and market not in vendor.supports_markets):
        raise ValueError(f"unsupported protocol for {datatype}/{source.provider}")


class MarketDefinition(DefinitionModel):
    schema_version: Literal[1] = Field(alias="schema")
    id: MarketId
    names: dict[str, str]
    timezone: str
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    order: int = 100
    default_enabled: bool = False
    aliases: tuple[str, ...] = ()
    venues: tuple[Token, ...] = ()
    asset_types: tuple[AssetType, ...] = Field(min_length=1)
    symbol: SymbolRules
    samples: tuple[Sample, ...] = Field(min_length=1)
    sources: dict[str, tuple[Source, ...]]
    calendar: Calendar | None = None
    indices: tuple[Index, ...] = ()
    benchmark: Code | None = None
    benchmark_fallback: Code | None = None
    paper: Paper | None = None

    @model_validator(mode="after")
    def validate_market(self) -> MarketDefinition:
        if self.id == "ALL":
            raise ValueError("ALL is reserved for filters")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("invalid market timezone") from None
        for names in (self.names, *(index.names for index in self.indices)):
            if any(not names.get(lang, "").strip() for lang in ("zh-CN", "en-US")):
                raise ValueError("Chinese and English names are required")
        indices = {index.symbol for index in self.indices}
        if len(indices) != len(self.indices):
            raise ValueError("duplicate index")
        if any(code and code not in indices for code in (self.benchmark, self.benchmark_fallback)):
            raise ValueError("benchmark references an undeclared index")
        for kind, sources in self.sources.items():
            if not sources or (kind != "catalog" and len({s.provider for s in sources}) != len(sources)):
                raise ValueError(f"missing or duplicate {kind} provider")
            for source in sources:
                validate_source(self.id, kind, source)
        if not set(self.asset_types).issubset({sample.asset_type for sample in self.samples}):
            raise ValueError("each asset type requires a symbol sample")
        return self


def canonical_symbol(raw: str, rules: SymbolRules) -> str:
    """Normalize a code after its market and any explicit suffix were resolved."""
    if rules.normalizer == "digits":
        if not re.fullmatch(r"[0-9]+", raw):
            raise ValueError("invalid numeric symbol")
        width = rules.width
        if width is None or len(raw) > width or (not rules.pad and len(raw) != width):
            raise ValueError("incorrect numeric symbol width")
        return raw.zfill(width)
    if not re.fullmatch(r"[A-Z][A-Z0-9]{0,13}(?:[.\-][A-Z0-9]{1,6})?", raw):
        raise ValueError("invalid ticker")
    return raw
