# MCP batch import for live holdings

Connect a Streamable HTTP MCP client to `POST /mcp` with a Bearer PAT from Settings. The default scope, `mcp:read`, grants the established assistant tools. Enable write access when creating a new PAT to grant `mcp:write` alongside `mcp:read`. Login JWTs are rejected. Existing tokens retain their scopes.

- `import_positions` accepts `account` or `account_id` and a `positions` array. Row-level account references can override the default. A missing named live account is created unless `create_account: false` is supplied.

For import, map securities code, market, cost price, and shares to `symbol`, `market`, `cost_price`, and `quantity`. Common Chinese column names such as `证券代码`, `市场`, `成本价`, and `持仓数量` also work. Supply `name` for a new security. Quantity is positive with up to eight decimal places. Cost is per share in the instrument's currency. Import performs no FX conversion. `invested_amount` and `trading_style` are optional.

Use `preview: true` to see proposed creations, updates, and deletions without persisting them. Preview IDs are provisional and the apply request resolves accounts again. Repeat with `preview: false` to apply. Omitted positions are kept unless `remove_missing: true` is explicitly supplied. Unsupported markets, invalid quantities, duplicate rows and write conflicts reject the batch and preserve existing holdings. HK codes with and without leading zeros resolve to the same saved security.
