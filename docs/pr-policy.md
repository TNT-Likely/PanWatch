# Pull request scope and acceptance policy

[English](pr-policy.md) | [简体中文](pr-policy.zh-CN.md)

PanWatch has limited maintainer review capacity. A contribution should deliver one independently usable behavior with evidence that a maintainer can reproduce. Completing a large implementation does not guarantee that its product scope will be accepted.

## Agree on scope before implementation

Discuss new markets, authentication modes, external account synchronization, new dependencies and architectural changes in an issue before implementation. Describe the user problem, smallest useful version, defaults, compatibility, supported capabilities and who will maintain it. Maintainer agreement on a proposal does not replace review of the implementation.

Separate independent features and unrelated cleanup. Each smaller PR must work after merging; do not split an unusable feature across required PRs merely to fit the budget. Shared prerequisites can be delivered first if they have their own acceptance criteria. New optional markets and connectors start disabled; advanced capabilities are accepted separately.

## Scope budget

The initial automatic budget is **20 production files and 800 added + deleted production lines**. Both limits apply. Tests, Markdown documentation and known lockfiles are excluded from this budget, but remain part of review. Workflows, runtime configuration and translations count. Renaming production code into an excluded path does not remove it from the count.

Exceeding the budget requires a smaller independently usable change or an explicit maintainer exception. These limits measure review load; staying below them does not prove that a PR has one purpose or that its behavior is correct. The values live in `.github/pr-policy.json` and can be adjusted after experience with the first rollout.

A maintainer applies `pr:scope-approved` to allow a justified cross-cutting change for the current head. The exception expires on a new push and must be reapplied after reviewing the new scope. It waives only the size limit, not evidence, correctness or an explicit request to split.

## Current requirements during the trial

Use the repository PR template. The body must contain meaningful `Background`, `Changes`, `Scope`, `Validation`, `Acceptance evidence`, `Boundaries and risks`, and `Follow-up` sections. Write the body in English; discussion can use either language. Use `type(scope): subject` for the English title. `None` is valid for Follow-up.

In Validation include `Tested commit:` with the current PR head (7–40 characters) and `Commands and results:`. After pushing, rerun checks appropriate to the change and update the report. Never mark unexecuted commands or author-provided claims as independently verified.

Acceptance evidence contains `Steps:`, `Expected:`, `Observed:` and `Evidence:`. Link a GitHub workflow/log, sanitized screenshot or recording, or include concise sanitized output. Evidence must be accessible from the PR; local-only paths are not a delivered report. Explain any check that is not applicable; bare placeholders, unchecked boxes, TODO, N/A or None do not count as evidence. The bot checks that material is supplied and tied to the head, not that its claims are true.

Evidence should match the change:

| Change | Relevant evidence |
| --- | --- |
| Focused bug fix | Before/after reproduction and relevant checks |
| UI behavior | Relevant tests and screenshots; light/dark and desktop/mobile where layout changes |
| Proxy or authentication | Real deployment/session flow, configured trust boundary, login/logout and existing access compatibility |
| Market extension | Enable/disable flow, small real-provider sample, symbol/currency/time validation and existing-market compatibility |
| Holdings import/sync | Preview/apply results, field ownership, failure preservation, unsupported records and currency handling |
| Documentation or tooling | Relevant preview/tool checks; explain why application tests or UI evidence do not apply |

Full-project tests and a browser report are not mandatory for every PR. Required checks depend on the affected behavior. Private positions, secrets and credentials must be removed from evidence.

## Publishing isolated QA evidence

During the trial, external pull requests that modify production files (`productionFiles > 0`) must run isolated local acceptance with the repository skill `.agents/skills/panwatch-local-delivery`. Include the offline ZIP link and `ZIP SHA256: <64-hex>` in `Validation` or `Acceptance evidence`.

All authors should use the [command-line publisher](../.agents/skills/panwatch-local-delivery/references/github-pr-attachments.md) for new reports, screenshots and recordings. Use one unlisted Gist per PR. Anyone with the link can read its history, so redact all files before publishing. If publication or verification fails, mark the evidence pending and retry with the same Gist. Do not upload through the browser.

Use a direct, anonymously downloadable URL of the form `https://gist.githubusercontent.com/<owner>/<32-hex-gist-id>/raw/<40-hex-gist-commit>/<report>.zip`. The Gist commit pins the file version. The PR head identifies the tested code. Existing GitHub PR file attachments remain valid for compatibility.

The `PR policy` bot checks the report without executing archive contents.

- The Gist URL must resolve without redirects. The ZIP must be at most 20 MiB and match `ZIP SHA256`.
- The archive must contain `index.html`, `manifest.json`, and `SHA256SUMS` with valid checksums covering `index.html` and `manifest.json`.
- `manifest.json` must record `base_sha` matching the current PR head, a non-empty `run_id`, `skill_version >= 1.3.0`, and no recorded failing acceptance checks (`summary.failed == 0`).
- Private files (`credentials.json`, `.env*`, `*.db`, `*.sqlite*`, `*.pem`, `*.key`, browser storage state) and obvious unredacted secrets are rejected.

Automatic exemptions:

- Pull requests authored by configured repository maintainers (`qaReport.exemptAuthors` in `.github/pr-policy.json`, currently `TNT-Likely`) are exempted from the mandatory ZIP check.
- Pull requests with 0 production files (tests, Markdown documentation, or lockfiles only) are exempted.
- Maintainers can apply `pr:qa-exempt` to waive the ZIP requirement for one reviewed head on small external changes; pushing a new commit automatically revokes the label.

## Checks and rollout

**PR materials lint** runs on open, edit, reopen, push, draft transitions and label changes, plus a daily reconciliation. It loads trusted policy from the default branch. Keep `PR_POLICY_MODE=enforce` and the existing required `PR policy` context. `PR_LINT_MODE` defaults to `audit`, which shows the new material rules in the job summary alongside the existing gate. The trial projects the attachment requirement. Only the active policy downloads and verifies reports.

Observe for at least seven days. Review docs, small fixes, high-risk changes, forks, drafts, pushes and failing CI. A maintainer can then set `PR_LINT_MODE=enforce` and dispatch the workflow to reconcile open PRs. Restore `audit` to roll back the material rules. There is no time-based switch.

### Risk-based materials after promotion

- Use an English `type(scope): subject` title and English body. Keep the seven sections or use `## Why`, `## Summary` and `## Testing`. Docs and tests may omit Why. For docs alone, a brief description and verified outcome suffice. Scope and revision are computed. Any manual tested SHA must match the current head.
- Fixes need an added regression test, a repeatable before/after check on a `Regression:` line in Testing, or the four acceptance fields. UI changes need tests or an `Evidence:` line pointing to the changed interaction, screenshots or recording.
- Sensitive paths include permissions, holdings and imports, strategies, simulated trading, migrations, notifications, dependencies and workflows. Renames check both paths. For these changes every author supplies `## Risks` with boundaries and recovery, the four fields in `## Acceptance evidence` and the isolated ZIP described above. A maintainer can verify alternative integration evidence and grant `pr:qa-exempt` for that head only. Ordinary changes need no ZIP. A human still reviews evidence quality.

The bot maintains `pr:needs-work`. Maintainers request scope or evidence changes with `pr:needs-split` or `pr:needs-evidence`. Drafts and `pr:hold` pause the clock with a pending status. Compliance clears it. Edits and new heads start a fresh wait. The same notice is updated on day seven and flagged for manual triage on day 30. No PR is automatically closed.

### Code checks

`Application regression` runs with read-only permissions on `pull_request`. `PR lint` records the submitted head and tested merge revision, aggregating Ruff, ESLint and applicable application, timezone and native runtime jobs. Unmatched jobs are explicitly skipped. Missing, failed or cancelled applicable jobs cannot pass. Diagnostics are compared within a file by rule, message and trimmed source line, counting repeated instances on both revisions.

Add `PR lint` to branch protection separately after observing every path. To roll back, remove that additional requirement before disabling the job. Keep `PR policy` required.
