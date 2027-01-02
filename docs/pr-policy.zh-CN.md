# PR 范围与验收规范

[English](pr-policy.md) | [简体中文](pr-policy.zh-CN.md)

PanWatch 的维护者验收精力有限。每个贡献应完成一个可独立使用的行为，并提供可复核的验收材料。实现已经完成，不代表产品范围一定会接收。

## 先确定产品范围

新增市场、认证模式、外部账户同步、新依赖和架构调整，开发前先通过 Issue 讨论用户问题、最小可用版本、默认行为、兼容性、支持能力和持续维护责任。方案得到认可之后，具体实现仍需评审。

独立功能与无关清理分开提交；每个小 PR 合入后都必须可用。不能为了过行数门槛，把不可用的半套功能切成几个必须一起合入的 PR。有独立验收价值的公共基础可以先交付。新市场和连接器默认关闭，高级能力逐项评估。

## 改动规模门槛

初始自动门槛为 **20 个生产文件、800 行生产代码新增加删除**，两项都需满足。测试、Markdown 文档和已知 lockfile 不计入这个门槛，但仍属于评审范围；工作流、运行配置和翻译计入。把生产文件重命名到排除目录也不会消除原来的计数。

超过门槛时，拆成可独立交付的版本，或由维护者明确批准范围例外。规模门槛用于控制验收负担，小于门槛也不代表功能聚焦或实现正确。数值保存在 `.github/pr-policy.json`，可以根据首轮执行情况调整。

维护者添加 `pr:scope-approved`，可为当前 head 批准有必要的跨模块改动。新推送后例外失效，需重新审阅再添加。例外只豁免规模，不豁免验收材料、正确性或明确的拆分要求。

## 试运行期间的现行验收要求

使用仓库 PR 模板，正文以英文填写 `Background`、`Changes`、`Scope`、`Validation`、`Acceptance evidence`、`Boundaries and risks`、`Follow-up`。讨论可使用中文或英文；英文标题采用 `type(scope): subject`。Follow-up 无后续事项时可以填写 None。

Validation 填写 `Tested commit:`，指向当前 head 的7–40位哈希，并填写 `Commands and results:`。新推送后执行与改动相关的检查并更新报告，不要把未执行命令或作者声明写成已独立验证的结果。

Acceptance evidence 包含 `Steps:`、`Expected:`、`Observed:`、`Evidence:`。提供 GitHub 工作流/日志、脱敏截图或录屏链接，或者直接贴简洁的脱敏输出。材料应能从 PR 访问，本地文件路径不能当成交付报告。不适用的检查需解释原因；注释、空勾选框、TODO、单独的 N/A 或 None 不算证据。机器人只能核对材料是否填写并关联当前提交，无法证明声明真实。

按实际风险提供证据：

| 改动 | 相关证据 |
| --- | --- |
| 小范围修复 | 前后复现与相关检查 |
| UI 行为 | 相关测试与截图；涉及布局时覆盖明暗主题、桌面和手机 |
| 代理/认证 | 真实部署与会话流程、信任边界、登录退出、既有访问方式兼容 |
| 新市场 | 开关流程、小量真实行情样本、标的/币种/时间校验、成熟市场兼容 |
| 持仓导入/同步 | 预览和应用结果、字段归属、失败保留、未支持记录与币种处理 |
| 文档/工具 | 对应预览或工具检查；说明为何无需业务测试或 UI 验收 |

每个 PR 不必都跑完整项目测试或提交浏览器报告，检查范围与变更匹配即可。材料必须移除个人持仓、密钥与凭据。

## 发布隔离验收证据

试运行期间，修改生产代码（生产文件数 `> 0`）的**外部贡献者 PR** 必须使用仓库技能 `.agents/skills/panwatch-local-delivery` 执行隔离验收，并在 `Validation` 或 `Acceptance evidence` 中附上离线报告 ZIP 下载链接与 `ZIP SHA256: <64位哈希>`。

所有作者均通过[命令行发布工具](../.agents/skills/panwatch-local-delivery/references/github-pr-attachments.md)发布新报告、截图和录屏。每个 PR 使用一个未公开列出的 Gist。任何知道链接的人都能读取其历史版本，所有文件必须先脱敏。发布或验证失败时标记待处理，复用同一 Gist 重试，不使用浏览器上传。

使用可匿名直接下载的固定链接 `https://gist.githubusercontent.com/<owner>/<32-hex-gist-id>/raw/<40-hex-gist-commit>/<report>.zip`。Gist 的完整提交哈希用于固定文件版本，PR head 用于标识被测源码。为兼容已有 PR，原有 GitHub 附件链接仍可校验。

`PR policy` 机器人只读校验 ZIP，不执行包内代码。

- Gist 链接须直接返回文件，不允许重定向。ZIP 上限为 20 MiB，实际字节 SHA256 必须与正文 `ZIP SHA256` 一致。
- 包内必须包含非空 `index.html`、`manifest.json` 和 `SHA256SUMS`，且 `SHA256SUMS` 覆盖 `index.html` 与 `manifest.json` 并全部校验通过；
- `manifest.json` 必须包含匹配当前 PR head 的 `base_sha`、非空 `run_id`、`skill_version >= 1.3.0`，且不存在失败项（`summary.failed == 0`）；
- 自动拒绝夹带私密文件（`credentials.json`、`.env*`、`*.db`、`*.sqlite*`、`*.pem`、`*.key`、浏览器 storage state）或明显未脱敏密钥的压缩包。

自动豁免规则：

- 仓库维护者本人的 PR（在 `.github/pr-policy.json` 的 `qaReport.exemptAuthors` 中配置，默认 `TNT-Likely`）自动豁免，无需强制上传 ZIP；
- 生产文件数为 0 的 PR（纯测试、纯 Markdown 文档或 lockfile）自动豁免；
- 维护者可为小范围外部 PR 添加 `pr:qa-exempt` 标签豁免当前 head 的报告要求；新推送后标签自动失效。

## PR 检查与启用方式

**PR materials lint** 在 PR 创建、编辑、重开、推送、草稿切换和标签变化后运行，每天复查。仅从默认分支加载策略。已有的 `PR_POLICY_MODE=enforce` 继续发布 `PR policy`，请保留原有分支保护。`PR_LINT_MODE` 默认 `audit`，在 Actions 摘要对照新规则，原验收要求仍决定状态。试运行只预判新规则的报告要求，实际门禁负责下载和校验附件。

先观察至少 7 天。用测试覆盖纯文档、普通修复、跨模块改动、外部贡献、草稿、切换提交和 CI 失败后，再由维护者将仓库变量 `PR_LINT_MODE` 改成 `enforce`，并手动运行一次该工作流。恢复 `audit` 可回到现行材料规则。两个变量职责独立，不会按日期自动切换。

### 新版材料规则

- 标题继续用英文 `type(scope): subject`，正文英文。原七节可沿用。短版用 `## Why`、`## Summary` 和 `## Testing`。只改文档或测试可省略原因，纯文档可以简述改动与已核实的结果。提交号和规模自动计算，手工提供的被测提交号必须匹配当前 head。
- 修复需增加回归用例或在 Testing 填写独立的 `Regression:` 行，描述修复前后结果。也可沿用完整的四项验收证据。UI 改动需测试或 `Evidence:` 行，给出可复核的截图、录屏或操作路径。
- 高风险改动按实际文件判定，包括权限、持仓和导入、策略及模拟交易、迁移、外发通知、依赖和工作流。重命名检查两端。所有作者都要说明 `## Risks` 中的边界与恢复办法，填写 `## Acceptance evidence` 的四项，并提供上文的隔离 ZIP 或由维护者核对替代集成证据后为当前提交加 `pr:qa-exempt`。普通贡献无需 ZIP。规则不能判断证据质量，仍需人工评审。

`pr:needs-work` 由机器人维护。`pr:needs-split` 和 `pr:needs-evidence` 表示维护者要求拆分或补证。`pr:hold` 和草稿暂停计时，状态为等待。问题解决后清除计时。正文更新或新提交后重新计算等待时间。第 7 天更新同一条提示，第 30 天转人工复核，工作流不会自动关闭 PR。

### 代码检查

`Application regression` 通过只读的 `pull_request` 运行。`PR lint` 记录 head 与实际测试的合并提交，汇总 Ruff、ESLint、适用的应用回归、时区与运行时测试。按路径判定是否需要执行，未匹配的任务标记跳过。必需任务缺失、失败或取消均无法通过。基线与新代码用同一规则比较，按文件、规则、消息和去空白后的行内容计数。

观察所有场景后再单独将 `PR lint` 加入分支保护。回退时先移除新增的必过项再停用该任务，保留 `PR policy`。
