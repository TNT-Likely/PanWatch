---
title: "股票与个人持仓 MCP Server — 盯盘侠 PanWatch 接入 Claude Code、Cursor 与 OpenClaw"
headline: "原生股票与跨市场持仓 MCP Server"
description: "将你自托管的 A 股、港股、美股与场内 ETF 持仓、实时行情、交易所公告、TradingAgents 深度研报与价格提醒一键接入 Claude Code、Cursor、Cherry Studio 与 OpenClaw。"
keywords: "股票MCP Server,A股MCP,港股美股MCP,Claude Code股票插件,Cursor投研MCP,Cherry Studio股票工具,OpenClaw投资Skill"
kicker: "MODEL CONTEXT PROTOCOL · /MCP"
---

盯盘侠 PanWatch 原生内置符合最新规范的 **Streamable HTTP `/mcp` 服务端**与官方 **Agent Skill**。无需额外部署第三方爬虫脚本，即可把你的私有跨市场投资组合升级为 **Claude Code、Cursor、OpenClaw、Cherry Studio** 等 AI 客户端的有状态金融大脑。

## 30 秒极速接入

1. 登录你的 PanWatch Web 界面，进入 **「MCP 接入」(`/mcp-access`)** 页面创建个人访问令牌（`pwmcp_...`）。默认仅授予安全的 **`mcp:read`** 只读权限；需要让 Agent 帮你建提醒或批量同步持仓时再按需勾选 **`mcp:write`**。
2. 在终端一行命令绑定至 Claude Code（或其他支持 Streamable HTTP 的 MCP 客户端）：

```bash
# 绑定自托管 PanWatch MCP 端点
claude mcp add --transport http panwatch http://localhost:8000/mcp \
  --header "Authorization: Bearer pwmcp_你的个人令牌"

# 安装官方 Agent Skill（内置休市防幻觉、同名标的消歧与导入预览护栏）
npx skills add TNT-Likely/PanWatch --skill panwatch
```

---

## 为什么选择 PanWatch 作为金融 MCP 底座？

相比无状态的免费行情 API 脚本，PanWatch `/mcp` 提供真正的**个人投资上下文与工程级安全护栏**：

| 能力模块 | 包含工具数量 | 典型自然语言指令场景 |
|---|---|---|
| **跨市场持仓与账户透视 (`mcp:read`)** | 8 个只读工具 | “按券商账户汇总我当前的 A 股、港股、美股仓位占比和今日浮盈亏主因” |
| **实时行情、K 线与技术共振 (`mcp:read`)** | 7 个只读工具 | “拉取我自选里所有宽基 ETF 的日线 MACD/RSI 状态，找出处于超卖支撑位的标的” |
| **历史 9-Agent 研报与信号核验 (`mcp:read`)** | 9 个只读工具 | “调出上周腾讯控股的 TradingAgents 多空辩论报告，核对空方提示的风险点是否兑现” |
| **受控提醒与预览优先写操作 (`mcp:write`)** | 10 个可选写工具 | “给 NVDA 创建一条跌破 136 美元且 RSI 低于 42 的企微提醒，先预览给我确认” |
| **内置结构化投研 Prompts** | 4 套标准工作流 | 组合盘前体检、单票多空交叉核验、持仓风险集中度审计、提醒覆盖缺口扫描 |

---

## 四重安全与防幻觉设计

1. **分级最小权限令牌**：`pwmcp_` 令牌默认只读，随时可单独设置过期时间、一键吊销，每次工具调用完整记录在服务端 **MCP 审计日志**中。
2. **休市与数据新鲜度标注**：所有行情与持仓返回结构均携带交易所实时开休市状态与精确报价时间戳，配合官方 `panwatch` Skill 彻底杜绝大模型把周五收盘价当成周末盘中异动的幻觉。
3. **写操作「先预览后提交」契约**：批量导入自选或修改持仓必须先生成差异预览摘要，由人类明确确认后才落库。
4. **数据流向**。MCP 客户端连接你指定的 PanWatch 实例。使用云端模型前，请确认客户端会向模型发送哪些数据。

查看全部 34 个工具参数 Schema 与 Cursor / Cherry Studio JSON 配置片段：**[完整 MCP 与 Skill 技术文档](/zh/docs/mcp/)**
