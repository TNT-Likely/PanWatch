# MCP scheduled agents

Connect to `POST /mcp` with a Bearer PAT. Use `list_agents`, `list_agent_runs`, and `get_agent_run` with `mcp:read` to inspect schedules, effective notification channels, and run status.

With an explicitly granted `mcp:write`, use `update_agent` to change the schedule, enabled state, model, or notification bindings. Use `trigger_agent` to queue a manual run and receive a trace ID to poll. A running agent is not queued again by default. The agent uses its configured services and may send notifications.
