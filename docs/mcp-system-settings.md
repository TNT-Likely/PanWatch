# MCP system settings

Use a Bearer PAT to connect to `POST /mcp`. The read scope allows `get_system_settings` to inspect supported system settings and `list_access_tokens` to inspect token metadata. Proxy credentials are masked, and token listing omits plaintext, hashes, and IP addresses.

Grant `mcp:write` explicitly to use `update_system_setting`. Use the setting keys listed by discovery. Execution timezone is displayed and cannot be edited through MCP. A masked proxy value is a display value. Supply the complete replacement to change it.
