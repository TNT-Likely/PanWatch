<h1 align="center">盯盘侠 PanWatch — 自托管 AI 盯盘助手</h1>

<p align="center">
  <a href="README.md">English</a> | <a href="README.zh-CN.md">简体中文</a> | <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  管理 A 股、港股和美股持仓，监控行情与提醒，并通过 <a href="https://github.com/TauricResearch/TradingAgents">TradingAgents</a> 进行深度分析。自托管部署，可接入你选择的 OpenAI 兼容服务商或 Ollama 本地模型。
</p>

> **[下载桌面版](#快速开始)** · macOS / Windows
>
> **移动端测试招募** · [iOS 加入 TestFlight](https://testflight.apple.com/join/9Dn9fx7A) · [Android 封闭测试报名](https://github.com/TNT-Likely/PanWatch/issues/307)

<p align="center">
  <a href="#-功能一览">功能一览</a> · <a href="#核心功能">核心功能</a> · <a href="#快速开始">快速开始</a> · <a href="#详细说明">详细说明</a> · <a href="#支持项目">支持项目</a> · <a href="#贡献">参与贡献</a>
</p>

<p align="center">
  <a href="https://github.com/TNT-Likely/PanWatch/stargazers"><img src="https://img.shields.io/github/stars/TNT-Likely/PanWatch?style=flat&amp;logo=github&amp;color=yellow" alt="GitHub stars" /></a>
  <a href="https://hub.docker.com/r/sunxiao0721/panwatch"><img src="https://img.shields.io/docker/pulls/sunxiao0721/panwatch?logo=docker&amp;label=docker%20pulls&amp;color=2496ED" alt="Docker Pulls" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT" /></a>
  <a href="https://github.com/TNT-Likely/PanWatch/commits/main"><img src="https://img.shields.io/github/last-commit/TNT-Likely/PanWatch" alt="Last commit" /></a>
  <a href="https://github.com/TNT-Likely/PanWatch"><img src="https://img.shields.io/badge/PWA-installable-5A0FC8?logo=pwa&amp;logoColor=white" alt="PWA" /></a>
</p>

<p align="center">
  <a href="https://www.star-history.com/tnt-likely/panwatch">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/badge?repo=TNT-Likely/PanWatch&type=trending&theme=dark" />
      <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/badge?repo=TNT-Likely/PanWatch&type=trending" />
      <img alt="GitHub Trending Repository of the Day" src="https://api.star-history.com/badge?repo=TNT-Likely/PanWatch&type=trending" />
    </picture>
  </a>
</p>

![盯盘侠 PanWatch · TradingAgents 深度分析演示](docs/screenshots/zh-CN/tradingagents-demo.gif)

> 🧠 **持仓页点一下 → TradingAgents 9-Agent 投研团队接力分析 → 看多看空辩论 → 风控审查 → PM 决策书,3-5 分钟一条完整推理链,结论直推到你的 IM。**

<details open>
<summary>❤️ 赞助商</summary>

<a href="https://modelflare.dev/sign-up?utm_source=github&utm_campaign=panwatch"><img src="./docs/sponsors/modelflare_banner_zh.png" alt="Modelflare" width="720"></a>

感谢 **Modelflare** 赞助本项目！满血稳定不掺水，低成本享受全球 SOTA 模型。站点由美国 LLC 主体 Havenbyte LLC 运营，支持 GPT、Claude、Gemini、Grok 等主流模型和常用兼容协议，还支持 40 多种图片和视频模型，支持大陆正规商务合作。指定 OpenAI 分组提供 **65% / 75% / 85% 每日缓存命中率保障**；单笔充值 **US$20 解锁 GPT 0.015x**，**US$50 解锁 Claude 0.03x**。[**专属链接注册**](https://modelflare.dev/sign-up?utm_source=github&utm_campaign=panwatch)

<table>
  <tr>
    <td><a href="https://88api.net/sign-up?aff=W38W"><img src="./docs/sponsors/88api-logo.png" alt="88API" width="120"></a></td>
    <td><a href="https://88api.net/sign-up?aff=W38W"><b>88API Token 聚合平台</b></a><br><br>🧠 聚合 GPT、Claude、Gemini、Grok、DeepSeek、Kimi、GLM 等语言与编程模型；<br>🎨 图片模型：GPT-Image、Gemini、Grok 等；<br>🎬 视频模型：Seedance、Veo、MiniMax H3、Kling、Grok 等；<br>🎙️ 语音能力：Whisper、TTS 等。从文案、出图、改图，到视频生成与配音<br>🎁新用户注册送体验额度，可以检测模型能力。站内有人工客服值守！<br>👉香港正规企业运营 稳定供应 全绿满血 不降智 提供发票<br><br><a href="https://88api.net/sign-up?aff=W38W"><b>立即注册 →</b></a></td>
  </tr>
  <tr>
    <td><a href="https://laojuelv.com/kh/?utm_source=panwatch"><img src="./docs/sponsors/laojuelv-logo.png" alt="老倔驴" width="120"></a></td>
    <td><a href="https://laojuelv.com/kh/?utm_source=panwatch"><b>老倔驴 · 免五低佣开户</b></a><br><br>聚合十多家券商优惠费率，已帮助千人开户：<br>✅ 股票最低万 0.6<br>✅ ETF 玩家喜爱的YH：ETF 万 0.5 免五<br>✅ 两融利率最低破 2%，还有ETF专项 2.78%50 W即可。<br>✅ QMT 最低 5 万门槛，还有miniqmt能开<br>✅ 最终都是持牌券商经理对接开户<br>先比费率再开户，不花冤枉钱，费率常年随时更新欢迎收藏。<br><br><a href="https://laojuelv.com/kh/?utm_source=panwatch"><b>查看优惠费率 →</b></a></td>
  </tr>
  <tr>
    <td><a href="https://a6api.ai/?auth=register&amp;aff=mWTe5A4D"><img src="./docs/sponsors/a6api_banner_zh.webp" alt="A6 Token 交易所" width="120"></a></td>
    <td><a href="https://a6api.ai/?auth=register&amp;aff=mWTe5A4D"><b>A6 · AI Token 交易平台 · Token界拼多多</b></a><br><br>🛒 <b>万家竞价，一站比价</b><br>GPT 倍率低至 0.01。智能路由自动挑又快又省的渠道，一个 Key 用全网模型。<br><br>🛡 <b>保真渠道，假一赔十</b><br>严查掺水、假冒和 Token 虚标，价格低，品质不打折。<br><br>🎁 <b>每天免费 1000 万 Token</b><br>每天自动刷新，天天能用。每邀请 1 位好友注册，再送 1000 万，永不过期！<br><br>以上活动信息由赞助商提供。<br><a href="https://a6api.ai/?auth=register&amp;aff=mWTe5A4D"><b>立即注册 →</b></a></td>
  </tr>
</table>

</details>

## 📸 功能一览

| 持仓 · 多账户汇总 | 机会页 · AI 评分选股 |
|:---:|:---:|
| ![持仓管理](./docs/screenshots/zh-CN/portfolio.png) | ![机会页 AI 评分](./docs/screenshots/zh-CN/opportunities.png) |
| **模拟盘 · 净值曲线 + 绩效** | **个股深度详情** |
| ![模拟盘](./docs/screenshots/zh-CN/papertrading.png) | ![个股详情](./docs/screenshots/zh-CN/stock-detail.png) |
| **技术指标共振 · 一眼 MACD/RSI/KDJ** | **价格提醒 · 条件组合触发** |
| ![技术指标](./docs/screenshots/zh-CN/technicals.png) | ![价格提醒](./docs/screenshots/zh-CN/alerts.png) |

<details>
<summary>移动端截图</summary>

<img src="./docs/screenshots/zh-CN/mobile.png" width="300" /> <img src="./docs/screenshots/zh-CN/mobile-detail.png" width="300" />

> 📱 支持 PWA，移动端可「添加到主屏幕」当原生 App 用。

</details>

> 💡 如果盯盘侠对你有帮助，点右上角 ⭐ **Star** 支持一下 —— 这是对开源项目最好的鼓励，也能让更多人发现它。

## 核心功能

| 能力 | 可以做什么 |
|---|---|
| **持仓管理** | 管理多个券商账户，查看持仓和盈亏，设置交易风格；持仓数量支持小于 1 的碎股，最多 8 位小数。 |
| **AI 投研** | 由技术、情绪、新闻、基本面分析进入看多看空辩论、风控审查和投资组合经理决策。 |
| **定时 Agent** | 按已配置的周期，在对应市场交易日执行盘前、盘中和盘后工作流。 |
| **价格提醒** | 用 AND / OR 组合条件，设置冷却时间、日上限、到期时间和通知渠道。 |
| **机会发现** | 查看排序后的候选及其入场位、目标价和风险信息。 |
| **模拟盘** | 模拟按信号建仓和平仓，查看净值和绩效。 |
| **消息推送** | 通过 Telegram、企业微信、钉钉、飞书、Bark 或 Webhook 接收报告和提醒。 |
| **MCP 与 AI Agent** | 内置 Streamable HTTP `/mcp` 端点，支持按需分级 PAT（`mcp:read` / `mcp:write`）、内置投研 Prompts、审计日志与官方 Agent Skill，一键接入 Claude Code / Cursor / OpenClaw / Cherry Studio。 |
| **移动端** | 将 PWA 添加到主屏幕，在手机上使用同一套工作台。 |

A 股、港股和美股的股票与场内 ETF 共用搜索、自选、持仓、价格提醒、行情和 K 线流程。可按代码或名称搜索，例如 `510300`、`159915`、`02800`、`SPY`。标的类型会随自选保存；数据源名称未标明 ETF 的基金，可在选中后将类型设为 **ETF**。

ETF 深度分析使用基金上下文，不套用上市公司的财报。基金成分、净值、费用和跟踪误差暂未接入结构化数据。模拟盘沿用既有市场规则与成本模型，尚未模拟 ETF 专属 T+0 例外和费率。

导入 TradingView 自选和 Ghostfolio、盈透、富途持仓，先预览变更再确认应用。 [导入指南](docs/portfolio-source-import.zh-CN.md)

## 接入 AI Agent（MCP 与官方 Skill）

把你的自托管 PanWatch 实例直接接入 **Claude Code、Cursor、OpenClaw、Cherry Studio** 等 MCP 客户端，作为有状态的个人持仓与盯盘底座：

```bash
# 1. 在独立的「MCP 接入」页面（/mcp-access）创建令牌（默认只读；按需开启 mcp:write 管理提醒与持仓）
claude mcp add --transport http panwatch http://localhost:8000/mcp \
  --header "Authorization: Bearer pwmcp_你的令牌"

# 2. （可选）安装官方 Agent Skill，自动启用休市防幻觉、标的消歧与批量导入预览护栏
npx skills add TNT-Likely/PanWatch --skill panwatch
```

完整配置、24 个只读工具、10 个受控写工具与 4 个内置 Prompts 详见 [MCP 与 Skill 接入指南](docs/mcp.zh-CN.md)。

## 快速开始

### [PanWatch 桌面版 0.3.0](https://github.com/TNT-Likely/PanWatch/releases/tag/desktop/0.3.0)

选择 **Full** 可在电脑上直接运行服务，无需 Docker，也能切换到远端。只需通过 HTTPS 连接已有的 PanWatch Cloud 0.27.x 服务，选 **Lite**。

| 系统 | Full 完整版 | Lite 轻量版 |
| --- | --- | --- |
| macOS 14+ · Apple 芯片 | [Full DMG](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Full-macOS-arm64.dmg) | [Lite DMG](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Lite-macOS-arm64.dmg) |
| Windows 11 x64 | [Full EXE](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Full-Windows-x64-setup.exe) | [Lite EXE](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Lite-Windows-x64-setup.exe) |

Mac 安装包已签名并通过 Apple 公证。**Windows 安装包未签名**，SmartScreen 可能提示风险。缺少 WebView2 时需要联网补装。两个版本均需手动升级，建议先备份本机数据。

Full 首次在本机截取 K 线图时会下载并缓存截图组件，也可在**设置 → 工作区 → K 线截图组件**中提前下载。远端工作区由服务器处理截图。

[安装、升级与备份指南](docs/desktop-macos.zh-CN.md) · [SHA-256](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/SHA256SUMS.txt)

### 在服务器或 NAS 上运行 Docker

```bash
docker run -d \
  --name panwatch \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8000:8000 \
  -v panwatch_data:/app/data \
  sunxiao0721/panwatch:latest
```

访问 `http://localhost:8000`，创建登录账号。

通过 `TZ` 指定后台调度与通知静默时段的时区，例如 `-e TZ=UTC` 或
`-e TZ=America/New_York`。镜像默认使用 `Asia/Shanghai`，不会自动读取宿主机时区。
页面时间展示与提醒到期输入采用浏览器时区。[时区规则](docs/timezones.zh-CN.md)

<details>
<summary>首次配置</summary>

1. 访问 Web 界面，设置登录账号
2. 首次登录自动进入主流程，按自选、行情、AI、首次分析顺序完成；必做步骤不可跳过，可以暂停续接。随时从**引导中心**重新进入，中心还提供机会、模拟盘、助手、日常任务和数据源路线，各自保存进度，完成后可重走。直接点击高亮控件：主流程核验真实保存或测试结果，探索路线记录你确认已了解的提示
3. 主流程中，在**设置 → AI 服务商**配置服务、选择默认模型并测试连接，再主动生成首次分析；这会使用模型额度，结果在页面展示
4. 可选配置价格提醒和测试通知渠道。引导支持稍后处理和恢复，换浏览器或重启服务后保留进度；模型或渠道配置变更后需要重新测试
5. 基础流程跑通后，再配置定时 Agent 或体验 TradingAgents 深度分析，它们独立于首次分析设置

</details>

<details>
<summary>Docker Compose</summary>

```yaml
services:
  panwatch:
    image: sunxiao0721/panwatch:latest
    container_name: panwatch
    environment:
      TZ: "Asia/Shanghai"
    ports:
      - "8000:8000"
    volumes:
      - panwatch_data:/app/data
    restart: unless-stopped

volumes:
  panwatch_data:
```

```bash
docker compose up -d
```

修改 `environment.TZ` 为所需 IANA 时区，再执行 `docker compose up -d` 重建容器。
修改前核对已有 cron 和静默时段：同样的 `09:00` 将对应不同时间点。保留数据卷。

</details>

<details>
<summary>首次启动与浏览器安装</summary>

镜像已包含 Playwright 的系统依赖。用于截图的 Chromium 无头浏览器会在首次启动时下载到挂载卷（默认 `/app/data/playwright`），需要网络可达，可能耗时几分钟。

不需要截图等浏览器能力时，可设置 `PLAYWRIGHT_SKIP_BROWSER_INSTALL=1` 跳过安装。

</details>

## 为移动版升级 PanWatch

原生 App 通过 HTTPS 连接你的 PanWatch 服务。建议升级到 [PanWatch 0.24.2](https://github.com/TNT-Likely/PanWatch/releases/tag/0.24.2)，以使用移动通知收件箱、分账户持仓明细，以及基于服务端数据的对话。[0.23.0](https://github.com/TNT-Likely/PanWatch/releases/tag/0.23.0) 支持研判、持仓指标、价格盯盘和机会筛选。[0.21.0](https://github.com/TNT-Likely/PanWatch/releases/tag/0.21.0) 起支持基础移动连接。

1. 备份现有数据卷或挂载目录，并继续把它挂载到 `/app/data`。
2. 使用 Docker Compose 时，将现有服务的镜像改为 `sunxiao0721/panwatch:0.24.2`，再执行 `docker compose pull panwatch` 和 `docker compose up -d panwatch`。使用 `docker run` 时，拉取该镜像，用原有环境变量、端口及数据挂载重建容器。
3. 登录 Web 核对持仓。在 App 重新检测原有 HTTPS 地址并用原账号登录，或点击 Web 通知铃铛左侧的手机按钮，生成二维码并批准这台手机。重新连接并批准所需权限，即可使用新开放的功能。

移动对话会使用网页助手的模型配置。可在网页版 **设置 → AI** 中选择默认模型。

### 参加移动版测试

- **iOS** · [打开 TestFlight 邀请](https://testflight.apple.com/join/9Dn9fx7A)并安装 PanWatch。
- **Android** · [在报名 Issue 申请加入](https://github.com/TNT-Likely/PanWatch/issues/307)。Google 账号将在 24 小时内加入名单。用同一账号[加入 Google Play 封闭测试](https://play.google.com/apps/testing/com.tntlikely.panwatch)后安装 PanWatch。

升级服务后，点击 Web 通知铃铛左侧的手机按钮，也可以打开 **设置 → 连接手机**。用 PanWatch 扫描新生成的二维码，在 Web 批准连接，再核对 App 中的持仓。

[反馈移动版测试问题](https://github.com/TNT-Likely/PanWatch/issues/new?template=mobile_beta_feedback.yml)时，请填写平台、App 和服务版本、复现步骤及错误提示。提交前请移除二维码、服务地址、凭据和真实持仓。

## 详细说明

<details>
<summary>定时 Agent 与深度分析</summary>

| Agent | 用途 |
|---|---|
| **盘前分析** | 综合隔夜走势、新闻和技术形态，形成操作计划。 |
| **盘中监测** | 在开市时监控行情异动与技术信号。 |
| **盘后日报** | 复盘当日交易，为下个交易日准备计划。 |

执行周期可配置。自动运行在采集和分析前过滤交易所休市日，盘中任务还需满足交易时段。

点击持仓旁的脑图标，可启动 TradingAgents 深度分析。四类分析师进入看多看空辩论、风控审查和投资组合经理决策，推理过程可在应用内查看，也可通过配置的通知渠道推送。耗时和费用取决于选择的模型与配置。

[深度分析流程图](docs/tradingagents-flow.md) · [后端架构](src/ARCHITECTURE.md)

</details>

<details>
<summary>交易日历与执行规则</summary>

- 点击市场状态栏，可对照三个市场未来 14 个日期是否交易。开盘和交易时段换算为浏览器所在时区；交易日期和当前状态按各市场当地日期判断。
- 非交易日显示休市，当日交易结束后显示已收盘。北京时间周六上午，纽约可能仍是周五收盘后。
- 应用内置 2026 年公布的休市日与半日市；启动只预热过去 30 天、未来 90 天，不请求全历史日历。未公布年份的工作日显示日历待更新，并暂停自动执行；跨年前需补充下一年度数据。
- 保留已配置的 Agent Cron / 间隔，执行与时间预览共用交易日过滤。价格提醒的“全天”也只在交易日生效。
- 模拟盘成交必须处于对应股票市场的交易时段；模拟盘通知按各交易所当地时间调度，兼容半日市与美股夏令时变化。
- A 股模拟持仓遵循 T+1：按上海时区的买入日期计算，当日买入不可自动或手动卖出，下一交易日起可卖，无需等满 24 小时。锁定期间继续更新行情和浮盈亏；止损、止盈及其他退出条件在可卖时重新检查，按当时行情成交。
- 模拟资金交收与可卖规则分别计算：A 股 T+1 交收，卖出款当日可继续买入；港股 T+2、美股 T+1，按现金账户策略，仅用已交收且未占用的资金买入。页面区分现金余额、购买力、已交收可用资金与待交收卖出款。买入时立即占用资金；交收仅释放可用额度，不重复增加现金或盈亏。
- 交收日期按市场当地日历计算：港股半日市不交收，美股 Columbus Day 和 Veterans Day 即使交易也不交收。模拟在交收日期开始时释放资金，不模拟日内清算批次、提现截止时间、融资、换汇或券商垫资。已有余额视为已交收期初资金，不追溯锁定历史成交；后续日历未更新时，新待交收款继续保持待交收状态。
- 规则依据：[港交所交收及半日市安排](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2025/ce_SEHK_CT_075_2025.pdf)、[美国 SEC T+1](https://www.sec.gov/exams/educationhelpguidesfaqs/t1-faq)、[DTC 2026 年交收假期](https://www.dtcc.com/-/media/Files/pdf/2025/10/15/23034-25.pdf)。

</details>

<details>
<summary><b>专业技术分析</b></summary>

- **趋势指标**：MA 多空排列、MACD 金叉死叉、布林带突破
- **动量指标**：RSI 超买超卖、KDJ 钝化与背离
- **量价分析**：量比异动、缩量回调、放量突破
- **形态识别**：锤子线、吞没形态、十字星等 K 线形态
- **支撑压力**：自动计算多级支撑位和压力位

</details>

<details>
<summary><b>价格提醒</b></summary>

- 支持价格、涨跌幅、成交额、量比等条件组合（AND / OR）
- 支持仅交易时段 / 交易日全天生效、冷却时间、日触发上限、重复触发模式
- 到期时间使用弹窗内日期面板 + `HH:mm` 输入，留空表示永不过期
- 可按规则选择通知渠道，不选则走系统默认渠道

</details>

<details>
<summary>环境变量</summary>

| 变量名 | 说明 | 默认值 |
|--------|------|--------|
| `AUTH_USERNAME` | 预设登录用户名 | 首次访问时设置 |
| `AUTH_PASSWORD` | 预设登录密码 | 首次访问时设置 |
| `JWT_SECRET` | JWT 签名密钥 | 自动生成 |
| `DATA_DIR` | 数据存储目录 | `./data` |
| `TZ` | 后台 Agent 调度与通知静默时段的部署时区；页面展示和输入采用浏览器时区 | `Asia/Shanghai` |
| `PLAYWRIGHT_SKIP_BROWSER_INSTALL` | 跳过首次 Chromium 安装（不需要截图时可用） | 未设置 |
| `LOG_LEVEL` | 控制台日志级别。默认 `INFO`（只输出业务事件 + 错误）；排查问题时设 `DEBUG` 可看到调度心跳、采集过程等底层日志。UI 日志板始终保留完整记录，不受影响 | `INFO` |
| `HTTP_PROXY` / `HTTPS_PROXY` / `http_proxy` | 出站 HTTP 代理。三种配置方式任选其一: ① 启动前 `export HTTP_PROXY=...`；② `.env` 里写 `http_proxy=http://host:port`；③ UI「设置 → 全局 HTTP 代理」。三者优先级:外部环境变量 > UI > `.env`。生效后所有 httpx 客户端走代理。`NO_PROXY` 默认包含 `localhost,127.0.0.1` | 未设置 |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | OpenTelemetry OTLP 导出端点(如 `http://jaeger:4318`)。**配置后**才启用 OTel trace 导出;留空则完全关闭(零副作用)。还需安装可选依赖 `requirements-otel.txt`。详见下方「OTel 导出」 | 未设置(关闭) |

</details>

<details>
<summary>本地开发</summary>

**环境要求**：Python 3.11+ / Node.js 24.14.0 / pnpm 9.15.9

```bash
# 一键开发（推荐）
make dev-api          # 启动后端（自动 venv+依赖，监听 :8000）
make dev-web          # 启动前端（自动 pnpm install，监听 :5183）

# 或手动
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python server.py                              # 后端 :8000

cd frontend && pnpm install && pnpm dev       # 前端 :5183
```

前端 dev server 跑在 `http://localhost:5183`，并把 `/api` 代理到 `127.0.0.1:8000`。

[前端 UI 约定与检查](frontend/UI_GUIDELINES.zh-CN.md)

</details>

<details>
<summary><b>技术栈</b></summary>

**后端**：FastAPI / SQLAlchemy / APScheduler / OpenAI SDK

**前端**：React 18 / TypeScript / Tailwind CSS / shadcn/ui

</details>

<details>
<summary><b>OTel 导出（可选，默认关闭）</b></summary>

PanWatch 内建一套自建可观测体系(结构化日志 `trace_id` 贯穿 / `agent_runs` 运行表 / TradingAgents 节点级进度与成本),开箱即用、无需任何外部组件。

在此之上,可**可选地**再挂一层标准 [OpenTelemetry](https://opentelemetry.io/) 导出,把 trace 送到 Jaeger / Tempo / Langfuse 等标准 APM。三类 span 映射:

- **Agent 一次运行** → root span(复用 `agent_runs` 的 `trace_id` 关联)
- **单次 LLM 调用** → `gen_ai` 子 span,遵循 [OpenTelemetry GenAI 语义约定](https://opentelemetry.io/docs/specs/semconv/gen-ai/)(`gen_ai.system` / `gen_ai.request.model` / `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` / `gen_ai.operation.name`),可被标准 APM 识别为一次模型调用
- **TradingAgents 节点** → 子 span(复用节点级进度回调)

**默认完全关闭**:不装依赖、不配 endpoint 时,导出层全程 no-op,不改变任何现有行为。

**开启三步**:

```bash
# 1. 安装可选依赖
pip install -r requirements-otel.txt

# 2. 配置 OTLP 端点(指向你的 collector / APM)
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
export OTEL_SERVICE_NAME=panwatch   # 可选,默认 panwatch

# 3. 正常启动;启动日志出现 "OTel 导出已启用" 即生效
python server.py
```

**本地起一个 Jaeger 验证**:

```bash
docker run -d --name jaeger -p 16686:16686 -p 4318:4318 \
  jaegertracing/all-in-one:latest
# 触发任意 Agent 运行后,打开 http://localhost:16686 选 service=panwatch 查看 trace
```

Langfuse / Tempo 同理,把 `OTEL_EXPORTER_OTLP_ENDPOINT` 指向对应 OTLP 入口即可。

</details>

<details>
<summary><b>发布（Docker 镜像）</b></summary>

本项目内置 GitHub Actions 发布流程：

- 打 tag（例如 `0.2.3`）会自动构建并推送 Docker 镜像
  - `sunxiao0721/panwatch:0.2.3`
  - `sunxiao0721/panwatch:latest`
- 也支持在 GitHub Actions 里手动触发（workflow_dispatch）指定版本号

需要在仓库 Secrets 中配置：

- `DOCKERHUB_USERNAME`
- `DOCKERHUB_TOKEN`

</details>

## 支持项目

### 赞助合作

欢迎品牌赞助与合作，点击 [sunxiaoyes@outlook.com](mailto:sunxiaoyes@outlook.com?subject=PanWatch%20sponsorship) 联系。

### 个人捐赠

PanWatch 完全免费开源。如果它节省了你的时间或改善了工作流，欢迎支持项目持续开发：

[![PayPal](https://img.shields.io/badge/PayPal-Donate-0070BA?logo=paypal&logoColor=white&style=for-the-badge)](https://paypal.me/sunxiaoyes)
[![Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/sunxiao)

<details>
<summary>支付宝 / 微信支付</summary>

| 支付宝 | 微信支付 |
|:---:|:---:|
| <img src="./docs/donate/alipay.png" width="160" alt="支付宝二维码" /> | <img src="./docs/donate/wechat.png" width="160" alt="微信支付二维码" /> |

</details>

<details>
<summary>USDT</summary>

**币安 Pay**（币安 App 内扫码转账）：

<img src="./docs/donate/binance.png" width="220" alt="币安 Pay 收款码" />

**链上 USDT（TRC20）**——任意 TRON 钱包扫码：

地址：`TKBV69B2AoU67p3vDhnJUbMJtZ1DxuUF5C`

<img src="./docs/donate/trc20.png" width="220" alt="USDT TRC20 地址二维码" />

</details>

## 贡献

欢迎提交 Issue 和 PR！环境配置、验证、多语言、自定义 Agent 和数据源开发请参考[贡献指南](CONTRIBUTING.zh-CN.md)。

想新增市场时，可按[市场接入指南](docs/market-plugins.zh-CN.md)从 YAML 模板开始。
社区交流（Telegram）：[t.me/panwatch](https://t.me/panwatch)

## License

[MIT](LICENSE)
