# Add a market

[简体中文](market-plugins.zh-CN.md)

If the existing symbol rules and data adapters cover your market, add `src/platform/markets/definitions/<lowercase-id>/market.yaml`. The backend discovers definitions on startup. Settings and market selectors read from the installed market catalog.

## Start with one YAML file

1. In a development checkout, copy the [market template](../frontend/public/guides/market.example.yaml) into the definitions directory. The example uses the synthetic ID `ZZ` and mock provider options to exercise market discovery and routing.

   ```sh
   mkdir -p src/platform/markets/definitions/zz
   cp -n frontend/public/guides/market.example.yaml src/platform/markets/definitions/zz/market.yaml
   ```

2. For a real market, rename the directory and update `id` together. Fill in the market details, symbol rules, and verified data sources using the table below. Keep `default_enabled: false` so each instance administrator can opt in.
3. Install dependencies and validate from the repository root. The test checks symbol samples from installed definitions and exercises catalog, search, quotes, and daily bars for the template with mocked responses.

   ```sh
   make setup-backend
   .venv/bin/python -m pytest -q tests/markets/test_market_registry.py
   ```

4. Start or restart the local backend with a separate data directory, then run `make dev-web`. As an administrator, open **Settings → Markets and base currency**, confirm the new market is off, and enable it to use it. Saved preferences take effect immediately. Keep at least one market enabled.

   ```sh
   DATA_DIR="$(mktemp -d)" make dev-api
   ```

   For a Docker deployment, build an image from the checkout containing your definition and recreate the container with that image. Market definitions ship with `src/`. The data directory stores instance preferences.

## Fields to change

| Field | What to set |
| --- | --- |
| `schema`, `id`, `names` | Set `schema: 1`. Use an ID of 2–12 uppercase letters and digits, starting with a letter. `ALL` is reserved. Use the lowercase ID for the directory and provide `zh-CN` and `en-US` names. IDs, names, and optional `aliases` must be unique across markets. |
| `timezone`, `currency`, `asset_types` | Supply an IANA time zone, a three-letter native currency, and the asset types you cover. The current asset types are `stock` and `etf`. |
| `symbol`, `samples` | Choose `digits` with `width` for fixed-width numeric codes, with zero padding enabled by default. Choose `ticker` for codes starting with a letter. Add prefixes and suffixes as needed. Provide at least one input and canonical symbol pair for each asset type. Quote numeric strings to preserve leading zeros. |
| `sources.catalog` | For the Eastmoney catalog, set `options.fs` to the upstream partition that covers your market. Set `search_classes` or `search_labels` to match live search results. Set `asset_type: etf` on a dedicated ETF partition when available. |
| `sources.quote`, `sources.kline` | Declare sources with verified coverage and a supported protocol. For a new market using Tencent, quotes require `options.prefix` and `options.layout`, and daily bars require `options.prefix`. Set provider enablement, credentials, and priority in the instance's data-source settings. |

See the [Hong Kong definition](../src/platform/markets/definitions/hk/market.yaml) for numeric symbol rules and the [US definition](../src/platform/markets/definitions/us/market.yaml) for ticker rules. The [definition schema](../src/platform/markets/schema.py) lists optional fields and supported parameters.

## When to change other files

| Requirement | Where to extend |
| --- | --- |
| The existing sources cannot supply the catalog, quotes, or bars | Extend the [PanWatch stock catalog](../src/platform/marketdata/stock_list.py) for catalog providers and the [marketdata vendors](../packages/marketdata/src/marketdata/vendors/) for quote and bar protocols. Follow the [contribution guide](../CONTRIBUTING.md#adding-or-changing-a-market-data-source) to register a new vendor and test it with mocks. |
| Show trading status or schedule jobs on trading days | Set `calendar.id` and local trading intervals in `calendar.sessions`. Add `src/platform/markets/calendars/<calendar.id>/<year>.yaml` with the published source, holidays, early closes, and applicable settlement exceptions. Weekdays without a valid annual calendar are marked unknown. See the [Hong Kong calendar](../src/platform/markets/calendars/hk/2026.yaml). |
| Show index quotes on the home page or use a research benchmark | Add `indices` with provider symbols to the same definition. Set `benchmark` to an index declared in that market. |
| Convert a new native currency in asset and P&L totals | Add a currency conversion route and tests to the [FX service](../src/platform/marketdata/fx_service.py). When a rate is missing, holdings retain their native amounts and totals show incomplete coverage. `currency` sets the market's native currency. The current base currencies are CNY, HKD, and USD. To add another base currency, extend the supported list and conversion tests. |
| Offer paper trading | Declare an existing `paper.policy` when it matches the market's execution and settlement rules and the calendar covers them. New rules require changes to [paper trading](../src/modules/paper_trading/) and its tests. |

## Validate the real market before submitting

- Look up a few known stocks and ETFs in an isolated instance. Check search classifications, canonical symbols, native currency, quote timestamps, volume units, and daily bar dates. Verify that an identical symbol in another market resolves independently.
- Verify the setting with a test holding. On disable, the holding moves out of the default list and totals into the disabled markets view. Re-enable the market and confirm that the holding returns. For a new currency, verify base-currency conversion and missing-rate behavior.
- If the market is missing, check the path, the directory name and `id`, naming conflicts, and the backend restart. If the market appears without quotes, check provider enablement and actual coverage. The template tests use mock responses. Verify upstream coverage separately.
