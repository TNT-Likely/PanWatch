# PanWatch 产品增长与演进路线图

[English](growth-roadmap.md)

> **核心判断**：PanWatch 现阶段的增长瓶颈不在于“缺少一级功能模块”，而在于工程深度领先于上手摩擦、差异化包装与外部流量入口。后续迭代坚持**克制扩张一级菜单**，优先投入**高杠杆生态接入、零摩擦体验、高频留存闭环与可持续分发**。

---

## 一、演进原则与反目标

### 优先投入原则
1. **先降摩擦，再扩能力**：把新用户“看到项目 → 跑通核心价值”的时间从 30 分钟压缩到 30 秒。
2. **拥抱外部 AI Agent 生态**：不再把 PanWatch 局限为封闭 Web 应用，而是做成 Claude Code / Cursor / OpenClaw / Cherry Studio 等客户端的**有状态个人投研与盯盘底座**。
3. **只补高留存、自带传播属性的小而锐功能**：每一项新能力都应直接解决高频流失点，或天然具备“晒单 / 演示传播”价值。

### 阶段性不做（Anti-Goals）
- 不再横向新增一级导航模块或复杂自定义策略 DSL 引擎；
- 不涉足实盘券商自动下单、加密货币、期权衍生品；
- 不做重型多租户商业 SaaS；
- 原生移动端（Android）阶段性降档，优先以 GitHub Releases 直接提供 APK + HTTPS 反向代理指南替代重度主线研发投入；
- README 现有赞助商区块保持原位不下移。

---

## 二、四大演进方向与状态

### 方向 1：AI Agent 底座（MCP Server + 官方 Skill + 生态分发）

**状态**：核心底座已合并（#344 / #345 / #346），正在补齐第二批高频工具并准备生态上架。

- **已完成**
  - Streamable HTTP `/mcp` 端点（`POST` / `GET 405` / `DELETE 204`）、工具 annotations、4 个内置投研 Prompts、审计日志与敏感参数脱敏；
  - 分权 PAT（默认 `mcp:read`，按需开启 `mcp:write`）、独立 `/mcp-access` 页面与 4 大客户端接入片段；
  - 19 个只读工具 + 8 个受控写工具（价格提醒 CRUD、账户与持仓维护、`import_positions` 预览→原子写入）；
  - 官方公开 Agent Skill（`skills/panwatch/`）+ 自动化同步校验测试 + `server.json` + 中英日文档。
- **近期补齐（v2 收口，工具总数控制在 ~33 个的 LLM 黄金区间）**
  - 自选股增删（`add_to_watchlist` / `remove_from_watchlist`，补齐“加自选 + 设提醒”闭环）；
  - 市场总览与机会池（`get_market_overview` 聚合三大指数与热点板块、`list_opportunities` 暴露 PanWatch 独有的机会候选与策略信号）；
  - 组合深度诊断（`get_portfolio_diagnostics` 整合风险诊断、基准对比与归因摘要）；
  - 预警命中历史（`list_alert_hits` 查询今日或单规则触发记录）；
  - `/mcp-access` 页面增加一键连通性自检，降低首次配置排错成本。
- **生态上架与传播清单（代码合并后执行）**
  - 提交 `server.json` 至官方 MCP Registry；
  - 提交收录至 Smithery、Glama、PulseMCP、mcp.so、`awesome-mcp-servers`；
  - 实测真仓 `npx skills add TNT-Likely/PanWatch --skill panwatch` 并发布至 skills.sh / OpenClaw ClawHub；
  - 录制 30–60 秒真实操作 GIF / 短视频（截图导持仓 → 组合诊断 → 创建盯盘提醒）。

---

### 方向 2：把“看到 → 爽到”从 30 分钟压缩到 30 秒（零摩擦转化）

**状态**：待启动。

1. **只读在线 Demo 站（`DEMO_MODE=1`）**
   - 内置一套脱敏的 A / 港 / 美股混合示例持仓、预生成好的 TradingAgents 多 Agent 完整辩论报告、组合诊断与模拟盘净值曲线；
   - 屏蔽所有写操作、敏感设置页与真实模型调用，部署至轻量公开节点，并将 GitHub `Homepage` 与 README 首屏入口直指 Demo。
2. **一键部署矩阵（覆盖 NAS 与家用服务器人群）**
   - 提供并上架 **1Panel、CasaOS、Unraid** 应用商店模板；
   - 补充 **Zeabur / Railway / Sealos** 一键部署模板。
3. **首启瘦身与零 API Key 体验**
   - 将 Playwright Chromium 改为按需下载或不阻塞服务首启；
   - 支持跳过首次强制引导，允许用户在未配置 AI Key 时先行使用实时持仓、行情 K 线、技术指标、价格提醒与示例研报，降低冷启动流失。

---

### 方向 3：补齐高频留存痛点 + 病毒式分享闭环

**状态**：待启动（底层 `import_positions` 已在方向 1 预铺垫）。

1. **券商持仓「截图一键识别导入」+ CSV 导入**（对应 `#39`、`#121`）
   - 在 Web 端支持上传同花顺 / 东方财富 / 富途 / IBKR 等券商持仓截图，由视觉模型解析为结构化清单，经预览确认后批量同步；
   - 同步提供标准 CSV/Excel 模板导入，彻底消除手工逐只录入的劝退点，同时天然适合制作 15 秒短视频演示。
2. **真实持仓「买入 / 卖出交易流水与已实现盈亏」**（对应 `#85`、`#86`、`#89`）
   - 为真实持仓补充轻量买卖交易记录，自动计算加权成本、分批减仓与清仓后的已实现盈亏，支持做 T 与历史复盘。
3. **脱敏分享卡升级（社区晒单传播）**
   - 基于现有 `DiagnosticsShareCard`、`BenchmarkShareCard` 等分享卡组件，增加**一键脱敏模式**（隐藏绝对金额与具体股数，仅展示收益率曲线、仓位占比、AI 评分与辩论摘要）+ 精简 GitHub 来源水印，方便用户分享至雪球、小红书、X 与投资交流群。

---

### 方向 4：核心链路稳定性止血 + 社区与内容分发

**状态**：持续推进。

1. **首次运行兼容性止血**
   - 针对中转模型与新模型增强 `RoleReport` 结构化输出容错降级（`#282`）与工具调用兼容（`#281`）；
   - 优化多市场行情源故障自动切换与可操作错误提示（`#255` / `#257`），修复升级兼容问题（`#267`）。
2. **仓库治理与协作提效**
   - 定期清理已实现的旧 Issue，开启 GitHub Discussions 承接策略讨论与自托管经验分享；
   - Android 客户端直接通过 GitHub Releases 分发 APK，配套 Cloudflare Tunnel / Tailscale 5 分钟 HTTPS 接入指南。
3. **可持续内容引擎（打破自然流量天花板）**
   - **公开可验证模拟盘挑战**：直接复用 PanWatch 的 `PaperTrading + Evaluations + BenchmarkShareCard`，在 X / 雪球 / 小红书连载《AI 多 Agent 模拟盘公开复盘 vs 沪深300 / 标普500》，定期公布胜率与错题复盘；
   - **硬核工程复盘投放**：将已模块化的 `packages/marketdata` 与 `packages/pan-investment-research` 沉淀为技术文章（多市场免费行情源防挂架构、如何约束投研 Agent 不编造价格与过期数据），投放 Show HN / r/selfhosted / r/LocalLLaMA / V2EX / 掘金 / HelloGitHub / 科技爱好者周刊。

---

## 三、推荐排期顺序

| 阶段 | 聚焦事项 | 预期成果 |
| --- | --- | --- |
| **Phase A（当前）** | 完成方向 1 收口：补齐 6 个高频 MCP 工具 + 连通性自检 + 生态目录上架 | 打通 MCP / Skill 自然流量入口 |
| **Phase B** | 方向 4 止血（模型容错与行情源降级）+ 仓库 Issue 整理与 Discussions | 提升新用户首次跑通成功率 |
| **Phase C** | 方向 2：`DEMO_MODE=1` 在线体验站 + 首启瘦身 + NAS / 云平台一键模板 | 显著拉升访客到 Star 转化率 |
| **Phase D** | 方向 3：Web 端截图/CSV 导持仓 + 买卖流水 + 脱敏分享卡 + 公开模拟盘内容连载 | 提升留存并形成社交自传播 |
