"""Resolve instrument codes and qualifiers using only installed definitions."""

from dataclasses import dataclass
from typing import Literal

from src.platform.markets.registry import MarketRegistry, get_registry, normalize_with_rules


@dataclass(frozen=True)
class InstrumentRef:
    market: str
    symbol: str
    currency: str
    kind: Literal["security", "index"] = "security"
    asset_type: str | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return self.kind, self.market, self.symbol


def resolve_symbol(
    raw: str, market: str | None = None, *, kind: Literal["security", "index"] = "security",
    registry: MarketRegistry | None = None,
) -> tuple[InstrumentRef, ...]:
    registry = registry or get_registry()
    raw = str(raw).strip().upper()
    explicit = registry.resolve_alias(market) if market else None
    if market and explicit is None:
        raise ValueError(f"unknown market {market!r}")
    if ":" in raw:
        prefix, raw = raw.split(":", 1)
        qualified = registry.resolve_alias(prefix)
        if qualified is None or (explicit and explicit.id != qualified.id):
            raise ValueError("unknown or conflicting market qualifier")
        explicit = qualified
    definitions = registry.list()
    qualified_ids = {
        definition.id for definition in definitions
        if any(raw.endswith(suffix) for suffix in definition.symbol.suffixes)
        or any(raw.startswith(prefix) and raw.removeprefix(prefix).isdigit() for prefix in definition.symbol.prefixes)
    }
    if explicit and qualified_ids and explicit.id not in qualified_ids:
        raise ValueError("symbol and market disagree")
    results = []
    for definition in (explicit,) if explicit else definitions:
        if qualified_ids and definition.id not in qualified_ids:
            continue
        if kind == "index":
            index = next((i for i in definition.indices if i.symbol.upper() == raw.lstrip(".")), None)
            if index:
                results.append(InstrumentRef(definition.id, index.symbol, definition.currency, kind))
            continue
        try:
            code = normalize_with_rules(definition, raw)
        except ValueError:
            continue
        sample = next((item for item in definition.samples if item.symbol == code), None)
        results.append(InstrumentRef(definition.id, code, definition.currency, kind, sample.asset_type if sample else None))
    return tuple(results)


def normalize_symbol(raw: str, market: str) -> str:
    matches = resolve_symbol(raw, market)
    if len(matches) != 1:
        raise ValueError(f"invalid symbol for market {market!r}")
    return matches[0].symbol
