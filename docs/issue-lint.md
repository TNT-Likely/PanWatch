# Issue lint

[English](issue-lint.md) · [简体中文](issue-lint.zh-CN.md)

Share the problem and one concrete example in English or Chinese, using the form or free text. Version and logs are optional. Do not share credentials, QR codes, private links or portfolio data. Use [private reporting](../SECURITY.md) for vulnerabilities.

## What runs

The default-branch workflow checks new Issues, body edits, reopens and author replies. It skips PR conversations, bots, locked or closed threads, known spam patterns and manual overrides. The workflow creation time is the lower bound. It fails closed without that timestamp. Existing issues cannot be enrolled by editing, reopening, commenting or the scheduled job.

- The default repository variable `ISSUE_LINT_MODE=audit` only produces a job summary. It lists numbers, suggested types, review reasons and possible matches. It never quotes user text or fetches attachments.
- After reviewing at least seven days of results and the offline tests, a maintainer can set `ISSUE_LINT_MODE=apply` for future openings. Restore `audit` to pause all writes. Issues opened in the trial are never backfilled.
- The optional writer adds a missing type (`bug`, `enhancement` or `question`). A complete report is silent. A missing detail gets one question and `needs-info`. Additional details update the same comment and remove the bot's own waiting label. Sensitive or urgent reports go to `needs-decision` without quoting details. Only a matching Actions bot marker and waiting label permit follow-up writes after opening.
- Maintainers can take over with `confirmed`, `needs-decision`, `keep-open` or a reply. Set `keep-open` on long-running community threads. The workflow never assigns owners, closes, locks, blocks, merges duplicates or contacts anyone outside the issue. Existing anti-spam enforcement is separate.

On Mondays at 02:31 UTC the job summarizes up to 100 recent eligible open issues since rollout. It compares local title tokens for suggestions only. A waiting prompt can receive a single inline reminder after 14 days. At 30 days only manual triage is suggested. No decision is made from inactivity or similarity alone.

Run `node --test .github/scripts/issue-lint.test.cjs` for offline event replay. No live credentials are needed.
