# MCP saved analysis reports

Connect to `POST /mcp` with a Bearer PAT that has `mcp:read`. Use `list_analysis_reports` to find saved analyses by agent, symbol, and analysis date. Pass `symbol: "*"` for market-wide reports.

Use `get_analysis_report` by report ID, or request the latest matching report by agent, symbol, and date. The response contains bounded report text and metadata. Common credential patterns in report text are masked. These tools read saved results without starting an agent.
