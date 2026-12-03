# MCP live account and position edits

Connect a Streamable HTTP MCP client to `POST /mcp` with a Bearer PAT from Settings. The default scope, `mcp:read`, grants the established assistant tools. Enable write access when creating a new PAT to grant `mcp:write` alongside `mcp:read`. Login JWTs are rejected. Existing tokens retain their scopes.

- `create_account` and `update_account` manage live account names, available funds, and enabled status.
- `create_position`, `update_position`, and `delete_position` manage local live holdings. Identify a position by its ID where supported, or by account, market, and symbol. Paper records are read-only.

Quantity is positive with up to eight decimal places.
