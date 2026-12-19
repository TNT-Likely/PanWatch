"""Discover market definitions without importing plugins or contacting providers."""

from __future__ import annotations

import json
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

import yaml

from src.platform.markets.schema import MarketDefinition, canonical_symbol

_DEFINITIONS_ROOT = Path(__file__).parent / "definitions"


class StrictYamlLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise ValueError(f"invalid or duplicate key {key!r}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_yaml(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if len(text) > 64_000 or any(isinstance(token, (yaml.AliasToken, yaml.AnchorToken)) for token in yaml.scan(text)):
        raise ValueError("YAML file is too large or contains aliases")
    value = yaml.load(text, Loader=StrictYamlLoader)
    if not isinstance(value, dict):
        raise ValueError("expected a YAML mapping")
    return value


def alias_key(value: str) -> str:
    return "".join(value.split()).casefold()


def normalize_with_rules(definition: MarketDefinition, raw: str) -> str:
    raw = raw.strip().upper()
    for suffix in sorted(definition.symbol.suffixes, key=len, reverse=True):
        if raw.endswith(suffix):
            raw = raw.removesuffix(suffix)
            break
    for prefix in sorted(definition.symbol.prefixes, key=len, reverse=True):
        if raw.startswith(prefix) and raw.removeprefix(prefix).isdigit():
            raw = raw.removeprefix(prefix)
            break
    return canonical_symbol(raw, definition.symbol)


class MarketRegistry:
    def __init__(self, root: Path):
        definitions = {}
        errors = {}
        alias_owners = {}
        for path in sorted(root.glob("*/market.yaml")):
            key = path.parent.name
            try:
                if not path.resolve().is_relative_to(root.resolve()):
                    raise ValueError("definition must be inside its root")
                definition = MarketDefinition.model_validate(load_yaml(path))
                if definition.id.lower() != key:
                    raise ValueError("ID must match the directory name")
                for sample in definition.samples:
                    if sample.asset_type not in definition.asset_types or normalize_with_rules(definition, sample.input) != sample.symbol:
                        raise ValueError(f"invalid sample {sample.input!r}")
                aliases = {alias_key(a) for a in (definition.id, *definition.aliases, *definition.names.values())}
                if aliases & {"", "all"}:
                    raise ValueError("empty or reserved market alias")
                for alias in aliases:
                    alias_owners.setdefault(alias, set()).add(definition.id)
                definitions[definition.id] = definition
            except (OSError, ValueError, yaml.YAMLError) as exc:
                errors[key] = str(exc)

        for alias, ids in alias_owners.items():
            if len(ids) > 1:
                for value in ids:
                    errors[value.lower()] = f"market alias {alias!r} conflicts with {', '.join(sorted(ids - {value}))}"
                    definitions.pop(value, None)
        self._definitions = MappingProxyType(definitions)
        self.errors = MappingProxyType(errors)
        self._aliases = MappingProxyType({
            alias: owner for alias, ids in alias_owners.items() if len(ids) == 1
            and (owner := next(iter(ids))) in definitions
        })
        self._ordered = tuple(sorted(definitions.values(), key=lambda market: (market.order, market.id)))
        digest = sha256()
        for definition in self._ordered:
            digest.update(json.dumps(definition.model_dump(mode="json"), sort_keys=True).encode("utf-8"))
        self.version = digest.hexdigest()

    def list(self) -> tuple[MarketDefinition, ...]:
        return tuple(definition.model_copy(deep=True) for definition in self._ordered)

    def get(self, market: str) -> MarketDefinition | None:
        definition = self._definitions.get(str(getattr(market, "value", market)).upper())
        return definition.model_copy(deep=True) if definition else None

    def require(self, market: str) -> MarketDefinition:
        if (definition := self.get(market)) is None:
            raise ValueError(f"unknown market {market!r}")
        return definition

    def resolve_alias(self, alias: str) -> MarketDefinition | None:
        return self.get(self._aliases.get(alias_key(alias), ""))


@lru_cache(maxsize=1)
def get_registry() -> MarketRegistry:
    return MarketRegistry(_DEFINITIONS_ROOT)


def installed_markets() -> tuple[MarketDefinition, ...]:
    return get_registry().list()


def get_market(market: str) -> MarketDefinition | None:
    return get_registry().get(market)
