<!--
Use an English title: type(scope): subject. One independently usable behavior per PR.
During the PR lint audit, keep the seven sections below. Once PR_LINT_MODE=enforce,
the short format (Why, Summary, Testing) is available. See docs/pr-policy.md
for regression, UI and high-risk evidence. Keep manual evidence current.
Read CONTRIBUTING.md and docs/pr-policy.md. Discuss expansions before implementation.
PR 标题与正文使用英文；先确定产品范围，再提交可独立使用的小版本。
初始门槛：20个生产文件 / 800行新增+删除，例外由维护者批准。
-->

## Background

<!-- Explain the user problem and why this change is needed. -->

## Changes

<!-- Describe implementation and behavior changes. -->

## Scope

<!-- Name the single user outcome and what is excluded.
Link the agreed proposal for new markets/auth/sync/dependencies/architecture.
Explain any size exception you are requesting. -->

## Validation

Tested commit:
<!-- Current PR head SHA (7–40 characters); update evidence after new pushes. -->

Commands and results:
<!-- Exact commands actually executed and their outcomes.
Explain why any otherwise relevant check is not applicable. -->

### Test report
<!-- During audit, required for external pull requests touching production code (exempt for docs/tests-only PRs,
repository owner PRs, or when a maintainer applies `pr:qa-exempt`).
After promotion, required only for high-risk paths for all authors unless exempted for this head.
Use .agents/skills/panwatch-local-delivery/scripts/publish-gist.cjs to publish sanitized
evidence to one unlisted Gist per PR. Anyone with the link can read it. Use verified raw
links pinned to the full Gist commit. The ZIP manifest must identify the tested PR head.
[Download the test report (ZIP)](https://gist.githubusercontent.com/<owner>/<gist-id>/raw/<40-hex-revision>/<report>.zip)
ZIP SHA256: <64-hex>
-->

## Acceptance evidence

Steps:
<!-- How a maintainer can reproduce the change. -->

Expected:
<!-- Expected behavior. -->

Observed:
<!-- Actual result at the tested commit. -->

Evidence:
<!-- Link CI runs, verified Gist images or recordings, or include concise sanitized output.
UI: relevant screenshots. Markets/auth/sync: affected boundaries and real flow.
Docs/tooling: focused checks and why business/UI checks do not apply. -->

## Boundaries and risks

<!-- Compatibility, upgrade/disable behavior, untested paths and limitations. -->

## Follow-up

<!-- Concrete deferred work, or None. -->
