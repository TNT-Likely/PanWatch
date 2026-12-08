# PanWatch MCP holdings

Connect a Streamable HTTP MCP client to `POST /mcp` with a Bearer PAT from Settings. The default scope, `mcp:read`, grants the established assistant tools and the account and position list tools. Login JWTs are rejected.

- `list_accounts` defaults to all accounts. `list_positions` defaults to live holdings. Specify `kind: "paper"` to inspect paper records.
