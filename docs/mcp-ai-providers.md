# MCP AI providers

Connect to `POST /mcp` with a Bearer PAT. With `mcp:read`, use `list_ai_providers` for models, defaults, and connectivity-test status. Credentials are masked and URLs expose only their origin.

An explicitly granted `mcp:write` allows managing provider and model records and setting the default model. API keys are write-only. Changing a provider origin requires a replacement key, clearing the key, or explicitly confirming that the existing key should be sent to the new host.

`test_ai_model` makes one request to the configured model and updates its last-test status. The response includes success or a failure code. It omits provider response bodies.
