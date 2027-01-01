# PanWatch MCP Server 与 Agent Skill 接入指南

[English](mcp.md) | [简体中文](mcp.zh-CN.md)

PanWatch 内置 **Model Context Protocol (MCP)** Streamable HTTP 服务端（`POST /mcp`），可将你自托管的 PanWatch 实例直接接入 **Claude Code、Cursor、OpenClaw、Cherry Studio、Windsurf、Codex CLI** 等任意兼容 MCP 的 AI 客户端，变成有状态的个人投资数据与盯盘底座。

## 1. 创建访问令牌（PAT）

1. 登录 PanWatch Web 界面，进入独立的 **MCP 接入** 页面（`/mcp-access`）。
2. 填写用途备注（例如 `Claude Code`），选择有效期，并确定权限范围：
   - **默认只读（`mcp:read`）**：读取持仓、账户、自选、行情、技术面、基本面、资金流、新闻、A 股公告、已保存的 TradingAgents 深度研报、价格提醒、监控健康与通知渠道列表。
   - **按需开启写入（`mcp:read` + `mcp:write`）**：额外支持增删改价格提醒、维护实盘账户/持仓，以及先预览后落库的批量导入持仓。
3. 点击 **创建令牌**，页面会一次性展示 `pwmcp_...` 明文令牌，并自动生成 **Claude Code / Cursor / Cherry Studio / OpenClaw** 一键复制配置。

> **安全边界：**
> - 登录 JWT 无法访问 `/mcp`，PAT 也无法访问普通 Web `/api/*` 接口。
> - 只读 PAT 在 `tools/list` 中不会看到任何写工具，强行调用写工具会被拒绝并记入审计日志。
> - 实例级系统设置、HTTP 代理、AI 服务商 API Key 及通知渠道 Webhook/密钥**绝不暴露给 MCP**。
> - 每次 MCP 调用都会写入脱敏审计日志，可在 **MCP 接入** 页面右侧审计日志面板实时核验。

## 2. 客户端接入示例

如为远程部署，请将 `http://localhost:8000` 替换为你的 HTTPS 域名。

### Claude Code

```bash
claude mcp add --transport http panwatch http://localhost:8000/mcp \
  --header "Authorization: Bearer pwmcp_你的令牌"
```

### Cursor（`.cursor/mcp.json`）

```json
{
  "mcpServers": {
    "panwatch": {
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer pwmcp_你的令牌"
      }
    }
  }
}
```

### Cherry Studio / Windsurf / 通用 Streamable HTTP 客户端

- **传输方式**：Streamable HTTP
- **端点 URL**：`http://localhost:8000/mcp`（或 `https://你的域名/mcp`）
- **请求头**：`Authorization: Bearer pwmcp_你的令牌`

### 安装官方 Agent Skill（可选，推荐）

配合仓库内置的官方 Skill（[`skills/panwatch/SKILL.md`](../skills/panwatch/SKILL.md)），让 Agent 自动先做标的消歧、核对三地开闭市时间避免误读旧价、引用研报时标明日期，并在批量导入持仓前强制走预览确认：

```bash
npx skills add TNT-Likely/PanWatch --skill panwatch
```

## 3. 内置 MCP Prompts（开箱即用工作流）

支持 MCP Prompts（`prompts/list`、`prompts/get`）的客户端接入后即可直接触发 4 个内置投研流程：

| Prompt | 参数 | 说明 |
| --- | --- | --- |
| `portfolio_daily_review` | `market?`（`CN`/`HK`/`US`/`ALL`） | 核对市场状态 + 账户持仓 + 行情/技术面 + 近期研报 + 生效提醒的每日组合复盘 |
| `stock_deep_brief` | `symbol`, `market?` | 标的消歧 + 交易状态 + 行情/技术/基本面/新闻（A 股含资金流与公告）+ TradingAgents 研报梳理 |
| `pre_market_checklist` | `market?` | 盘前交易日历 + 自选与持仓 + 盘前展望报告 + 价格提醒监控健康检查 |
| `alert_setup_and_audit` | `symbol?`, `market?` | 巡检提醒扫描心跳、日额度与投递状态，或协助安全创建/修改提醒 |

## 4. 工具清单

### 只读工具（`mcp:read`）

| 分类 | 工具名 | 用途与覆盖范围 |
| --- | --- | --- |
| **持仓与自选** | `get_portfolio` | 返回实盘与模拟盘持仓的紧凑文本摘要。 |
| | `get_watchlist` | 列出 A 股 / 港股 / 美股自选清单。 |
| | `list_accounts` | 结构化列出实盘账户（ID、名称、可用资金、启用状态、持仓条数）。 |
| | `list_positions` | 结构化列出实盘/模拟盘持仓，支持按 `scope`、`account_id`、`market`、`symbol` 过滤。 |
| | `get_portfolio_diagnostics` | 组合风险诊断（HHI 集中度、最大单仓、市场分布、现金仓位、风险提示），可选附加基准对比与收益归因。 |
| **行情与机会** | `search_stocks` | 按中文名或代码搜索精确 `(market, symbol, name, asset_type)`。 |
| | `get_market_status` | 查询 CN/HK/US 交易日历实时状态（交易中/休市/午休）、时区与时段。 |
| | `get_market_overview` | 聚合查询三大市场核心大盘指数与热门板块/热点股（实时失败时自动回退本地扫描快照）。 |
| | `get_stock_quote` | 获取个股最新行情快照（价格、涨跌幅、成交量）。 |
| | `get_technical_analysis` | 获取趋势、MACD、RSI、支撑位、压力位技术面摘要。 |
| | `get_kline` | 日 K 线（OHLCV），附数据源 `source` 与每根是否已收盘 `completed`（`limit` 1–250，默认 1 即最近一根已完成日 K；`include_unfinished` 可包含盘中当日 K 线）。 |
| | `get_stock_fundamentals` | 获取估值与基本面摘要。 |
| | `get_capital_flow` | A 股个股主力/超大单/大单/中单/小单资金流向（人民币）。 |
| | `get_stock_news` | 个股聚合新闻（`limit` 1–20，`since_hours` 1–720）。 |
| | `get_stock_announcements` | A 股监管公告元数据（`since_days` 1–365，`limit` 1–20）。 |
| | `get_northbound_flow` | 北向资金当日市场级快照（单位：亿元）。 |
| | `list_opportunities` | 查询 PanWatch 机会候选池与活跃策略信号（支持按市场、最低评分过滤）。 |
| **研报与监控** | `get_stock_suggestions` | 查询单只标的近期 AI 建议与分析摘录。 |
| | `list_analysis_reports` | 检索已保存的分析报告（含 `tradingagents`、`daily_report`、`premarket_outlook`）。可按标的、市场、Agent 或单个 `analysis_date` 精确筛选；`symbol` 传 `*` 只看整份市场报告。 |
| | `get_analysis_report` | 读取单份报告的截断正文（按 `report_id` 或 `symbol`，自动脱敏凭据片段）。只传 `agent_name` 返回该 Agent 最新一份整份市场报告，可再加 `analysis_date` 或 `symbol` 缩小范围。 |
| | `list_price_alerts` | 按标的、市场或启停状态筛选价格提醒。匹配总数为 `total`，其中已启用的数量为 `enabled_count`。`count` 只表示本页条数（默认 20，最多 50）。当 `has_more` 为真时，保持筛选条件不变，将 `next_offset` 作为下一次查询的 `offset`。 |
| | `list_alert_hits` | 查询价格提醒命中历史（默认今日命中，或按 `rule_id` 查单条规则历史与投递数）。 |
| | `get_monitoring_health` | 只读查询提醒扫描心跳、规则健康、日触发额度与分渠道投递统计。 |
| | `get_notification_channels` | 列出已配置通知渠道的 ID、名称、类型、启用与默认标记（不含密钥）。 |

### 业务写工具（需显式开启 `mcp:write`）

| 工具名 | 用途与防护 |
| --- | --- |
| `add_to_watchlist` / `remove_from_watchlist` | 幂等添加股票/ETF 到自选股，或移除无实盘持仓的自选标的并清理关联提醒。 |
| `create_price_alert` | 创建价格提醒，支持简易参数（`direction` + `target_price`）或完整 AND/OR `condition_group`。 |
| `update_price_alert` | 更新提醒阈值、组合条件、启停、冷却、日上限、到期时间或目标渠道。 |
| `delete_price_alert` | 删除指定提醒规则及其命中记录。 |
| `create_account` / `update_account` | 创建或更新实盘券商账户。 |
| `upsert_position` / `delete_position` | 新增、更新或删除单条实盘持仓（数量支持正数且最多 8 位小数，港股代码自动补零）。 |
| `import_positions` | 批量导入实盘持仓，支持中英文字段名。默认 `dry_run: true` 仅预览不写库；`dry_run: false` 事务落库，未列出的既有持仓保持不变。 |

`upsert_position` 和 `import_positions` 省略 `trading_style` 时，已有持仓保留原交易风格，新持仓默认使用 `swing`。要修改风格，请明确传入 `short`、`swing` 或 `long`。批量导入预览会同时显示原风格 `previous_trading_style` 和导入后的风格 `trading_style`。

## 5. 代码规范与协议说明

- 推荐使用标准代码：`600519`（CN）、`00700`（HK）、`AAPL`（US）；同时兼容 `SH600519`、`600519.SH`、`700.HK` 等常见写法并自动规范化。
- `/.well-known/oauth-protected-resource` 返回 RFC 9728 静态 Bearer 元数据，方便兼容客户端自动握手。
- `GET /mcp` 返回 `405 Method Not Allowed`（`Allow: POST, DELETE`），`DELETE /mcp` 校验 PAT 后返回 `204 No Content`。
- 用于 MCP 目录上架的标准元数据位于 [`server.json`](../server.json)。
