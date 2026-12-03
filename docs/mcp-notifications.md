# MCP notification channels

Connect to `POST /mcp` with a Bearer PAT. Use `list_notify_channels` with `mcp:read` to inspect channel types, status, defaults, and agent associations. Credentials appear only as configured flags and masks.

Grant `mcp:write` explicitly to create, update, enable, disable, set the default, or delete a channel. Supply credential fields directly without the surrounding webhook URL. An update preserves credentials that are omitted.

`test_notify_channel` sends a test message through the selected channel and bypasses quiet hours, like the web settings test. It reports delivery success or failure and updates the channel test status.
