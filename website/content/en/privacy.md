---
title: "Privacy Policy & Risk Disclosure — PanWatch"
headline: "Privacy Policy & Non-Financial-Advice Disclosure"
description: "Data sovereignty, mobile app HTTPS pairing & read-only credential security, ML Kit disclosure, and non-financial-advice risk disclaimer for PanWatch."
keywords: "PanWatch privacy policy,self-hosted stock app privacy,PanWatch mobile app privacy"
kicker: "PRIVACY & COMPLIANCE"
---

This policy covers **PanWatch**, maintained by the open-source PanWatch project (`TNT-Likely`), including the self-hosted web service, desktop client, and native mobile app.

## Official website analytics

The public website uses [Cloudflare Web Analytics](https://www.cloudflare.com/web-analytics/) to measure visits, referral traffic and page performance. The website counts clicks to GitHub, the download page and distribution channels, plus successful copies of the Docker command. A click does not confirm an installation.

We store daily totals by action, page section, language and referral category. The tab remembers the referral category in session storage. These counters contain no IP addresses, user IDs, search terms, clipboard text or portfolio data. The website skips these measurements when it receives a Do Not Track or Global Privacy Control signal. Self-hosted apps do not send these events.

## 1. Connecting to Your Self-Hosted Server

The mobile and desktop clients check compatibility directly against the HTTPS address you choose. Credentials or short-lived three-minute QR pairing codes are sent exclusively over HTTPS to your selected instance. Once approved by the server owner in PanWatch web settings, the server issues a **read-only device credential** stored in your operating system's secure storage for up to seven days (revocable anytime from the app or **Settings → Connect a phone**).

Camera access is optional if signing in with address and password. On Android, on-device QR recognition uses Google ML Kit, which may send SDK diagnostics and performance metrics to Google over HTTPS ([ML Kit Android data disclosure](https://developers.google.com/ml-kit/android-data-disclosure)).

## 2. Data Sovereignty & Third-Party Distribution

The operator of your self-hosted PanWatch instance controls all accounts, holdings, SQLite databases, LLM provider configurations, and server logs. Apple TestFlight / App Store and Google Play govern app binary distribution under their respective policies.

## 3. Not Financial Advice

PanWatch is an open-source tool for research and monitoring. All sample memos on `panwatch.beejz.com` and any outputs produced by user-configured AI models are strictly for informational and educational verification—never financial, legal, or investment advice. Report security issues privately via [SECURITY.md](https://github.com/TNT-Likely/PanWatch/blob/main/SECURITY.md).
