---
title: "TradingAgents Web UI & 9-Agent Stock Research — PanWatch Multi-Agent Workbench"
headline: "9-Agent Adversarial Stock Research with TradingAgents"
description: "Self-hosted visual workbench for TradingAgents across China A-shares, Hong Kong, and U.S. equities & ETFs. Four analysts, bull/bear debate, three-profile risk review, and PM memo."
keywords: "TradingAgents web UI,multi-agent stock analysis,open source AI stock research,bull bear debate LLM,Ollama local stock research,DeepSeek stock analysis"
kicker: "MULTI-AGENT RESEARCH · TRADINGAGENTS"
---

Asking a single LLM prompt whether to buy a stock often produces sycophantic bias or unverified hallucinations. PanWatch operationalizes the **nine-agent TradingAgents architecture** inside a production self-hosted workspace with full reasoning visibility.

## Four-Stage Adversarial Pipeline

1. **Four Concurrent Domain Analysts**: Technical (MA/MACD/RSI/KDJ/Bollinger/Support-Resistance), Market Sentiment, News & Disclosures, and Fundamentals (automatically switching to **ETF-native fund context** for listed ETFs like `510300`, `02800`, or `SPY`).
2. **Multi-Round Bull vs. Bear Debate**: Dedicated Bull and Bear researchers challenge each other's assumptions against the shared evidence trail before a Research Manager scores conviction.
3. **Three-Profile Risk Committee**: Aggressive, Neutral, and Conservative risk reviewers stress-test position sizing, volatility, and market-specific constraints (such as A-share T+1 lockups).
4. **Portfolio Manager (PM) Decision Memo**: Produces an auditable summary with entry zone, invalidation stop, target level, and complete reasoning topology—delivered straight to Telegram, WeCom, Feishu, DingTalk, Bark, or webhooks within 3–5 minutes.

Inspect complete sample outputs right now in our **[Public 9-Agent Sample Reports Gallery](/reports/)**.
