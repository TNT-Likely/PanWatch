# PanWatch MCP

Create a personal access token with `mcp:read` in Settings. Configure the client to use Streamable HTTP at `POST /mcp` with the issued token as the Bearer credential. The endpoint accepts a PAT and rejects a login JWT. Use `tools/list` to discover available input schemas.

The five assistant tools remain available: `get_portfolio`, `get_stock_quote`, `get_technical_analysis`, `get_stock_suggestions`, and `get_watchlist`.

| Market-data tool | Inputs and coverage |
| --- | --- |
| `get_capital_flow` | `symbol`, optional `market` (default CN). Uses the existing CN capital-flow client. Amounts are in CNY. |
| `get_stock_news` | `symbol`, optional `market` (default CN), `limit` (1–20, default 8), `since_hours` (1–720, default 168). Uses the existing news aggregator. HK and US results can be empty. |
| `get_stock_announcements` | `symbol`, optional `market` (default CN), `limit` (1–20, default 10), `since_days` (1–365, default 30). Uses the existing CN event source. |
| `get_northbound_flow` | No inputs. Uses the existing market-wide snapshot in units of 100 million CNY. Missing components can appear as null. |

Use symbols such as `600519` for CN, `00700` for HK, and `AAPL` for US. Entries retain available source and publication information. Data availability and rate limits follow the instance's existing providers.
