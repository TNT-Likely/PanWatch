# MCP price alerts

Connect to `POST /mcp` with a Bearer PAT. Use `list_price_alerts` with `mcp:read` to inspect saved rules and their enabled state.

Grant `mcp:write` explicitly to create, update, enable, disable, or delete rules. Select an existing saved stock by ID or by symbol and market. Use `direction` and `target_price` for a simple alert, or supply a condition group using the same condition types as the web UI. Updates and deletions follow the application's existing alert behavior.
