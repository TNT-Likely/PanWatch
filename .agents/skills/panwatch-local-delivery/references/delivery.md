# 报告、PR 与人工验收交付

完整执行证据置于私有 run 或 .docs/，不提交。源码、测试、技能和复用工具可提交。

## 本地报告包

在 run/report/ 内制作实际文件：

- index.html：离线可打开，先展示需求、操作、截图、业务数据对照、逐项状态和限制。
- OPEN.md：解压打开说明、版本、自动验收时间和当前人工验收环境状态。
- evidence/：脱敏截图和 JSON；引用使用包内相对路径。
- manifest.json：文件大小/hash、业务 SHA/内容 hash、构建 hash、run ID、技能版本/hash。为满足 `PR policy` 机械校验，至少包含顶层字段 `base_sha`（当前 PR head SHA）、`run_id`、`skill_version`（例如 `"1.3.0"`）以及 `summary`（含 `failed` 计数）。
- SHA256SUMS：文件校验表。先完成其他内容，再生成 manifest 的文件清单（不包含 manifest 自身和 SHA256SUMS）；最后校验表包含 manifest，排除校验表自身。ZIP 自身 hash 留在包外。

技术信息置于折叠附录。HTML 图片/样式/脚本均来自包内，不依赖 CDN、运行服务、file:// 或本机绝对路径。检查桌面和窄屏、长路径/JSON 换行及证据引用。

排除凭证、token、AI/通知密钥、真实持仓、DB、备份、原始日志、浏览器 storage state、环境文件和构建二进制。只公开合成数据和必要身份；从私有 manifest 选取脱敏字段，不直接复制本机路径与敏感配置。

ZIP 仅包含 report/ 公开内容。若本次需求有带编号的设计验收矩阵，打包脚本在封包前自动核对全部用例编号齐全、引用的证据文件均已打入 ZIP、且所有未执行／受限子场景已在报告正文与总览显式列出。打包前检查隐私、清单与引用，打包后解压至新目录核对路径、hash 和离线打开。报告是自动验收快照；另记交付时环境状态，不用旧 fixture 覆盖用户新数据。

## PR

完整功能交付默认自动提交本次源码、测试和可复用工具，推送本次用途分支，创建或更新 PR 并上传脱敏测试报告；用户已明确约定，无需重复询问。用户明确限制为仅本地、不推送、不建 PR 或不上传时遵循限制。先查询当前分支是否已有目标 PR，已有则更新，避免重复创建。检查提交范围及 git diff --check，不提交 .docs/、AGENTS.md 或他人改动，不直接推送 main。

PR 关联本次实际验证的源码 SHA／内容 hash 和构建 hash。提交前后核对内容一致，提交产生的新 SHA 与原验收快照的关系写入交付回执；不能只修改报告里的 SHA 来声称新版已验收。失败或未完成项必须显式说明，必要时用 draft PR 保留可审查结果。

英文 Conventional Commits 标题，正文使用当前 .github/PULL_REQUEST_TEMPLATE.md（满足 `.github/scripts/pr-policy.cjs` 机械校验的全部 7 个 `##` 小节与独立行字段）：

| 部分 | 应填写的实际内容 |
|---|---|
| Background | 用户问题、触发方式及影响 |
| Changes | 模块对应的最终行为 |
| Scope | audited head SHA、生产改动规模（排除测试、Markdown 与已知 lockfile 的文件数与增删行数）、纳入与排除范围，以及超预算时的拆分依据或规模豁免说明 |
| Validation | 独立行 `Tested commit:`（当前 head SHA 7–40 位）与 `Commands and results:`（已执行命令/结果、架构边界检查、实服 UI/API/runtime 覆盖、报告 ZIP 下载链接及 `ZIP SHA256:`） |
| Acceptance evidence | 独立行 `Steps:`、`Expected:`、`Observed:`、`Evidence:`，含**功能前后对比截图**（UI/可见功能必填，通过 GitHub Gist 或 PR 图片附件直接渲染）与证据链接 |
| Boundaries and risks | 失败、未执行、模拟边界、兼容性与依赖 |
| Follow-up | 确实延期的事项；没有则 `None.` |

默认以单个 PR 交付完整可独立验收的功能。PR 规模对照 `.github/pr-policy.json` 预算（默认 ≤ 20 个生产文件、≤ 800 行生产代码增删）：超过预算时，先按实际生产增删量说明拆分依据并拆分为可独立使用的 PR；若维护者已明确授权本次需求或当前 head 的规模豁免，则保留单 PR、在 `Scope` 简述豁免边界并确保当前 head 带有 `pr:scope-approved`。注意 `pr:scope-approved` 绑定单个 head SHA；在切换 base 或更新 PR 正文后，待排队中的 `PR policy` 工作流跑完再贴 `pr:scope-approved`，避免并发 `edited` 事件在 `labeled` 落盘前移除标签。

## 前后对比截图

所有涉及 UI、交互、导航或可见功能结果的 PR，均须在 PR 正文 `Acceptance evidence`（或 `Changes`）中嵌入**变更前（Before）与变更后（After）对比截图**（Markdown 并排表格），方便维护者无需解压 ZIP 即可直观评审：

- **Before**：基于目标基线分支（如 `main`）同场景截取；全新功能页面可展示变更前的原入口位置或空白/缺失状态并注明 `N/A (new page)`。
- **After**：基于本次最终隔离 QA 实服截取，覆盖核心状态（必要时含亮/暗色或窄屏）。
- **脱敏**：所有截图仅包含合成 QA 数据，严禁暴露真实持仓、密码、明文 PAT Token、API Key 或私密地址。
- **托管与直链方式**（不把截图提交到业务仓库）：
  1. 维护者账号提交的 PR 默认把 `.png` 推送到本 PR 专用的 Gist（与报告 ZIP 同一个，流程见 [GitHub PR 附件交付](github-pr-attachments.md)），用带固定 commit SHA 的 raw 图片地址（`https://gist.githubusercontent.com/<owner>/<gist_id>/raw/<commit>/<file>.png`）嵌入 Markdown；Gist 核验不过时回退 GitHub PR 编辑器图片附件；
  2. 嵌入前逐张核验链接：HTTP HEAD 返回 `200`、`image/png` 且 `content-length` 等于本地文件大小，下载一次对比 SHA256，防止断图；
  3. 仅纯后端/纯文档/无可见界面改动时，在 `Acceptance evidence` 明确写明不适用原因并附脱敏命令行/JSON 前后对照。

失败后独立复核成功仍保留原执行失败说明及必要精简证据，不要求长期保留失败 run 的全部依赖、数据和缓存；归档后按[资源清理](cleanup.md)回收。跨仓依赖仅列实际存在的版本。CI pending 与通过分开。合并方式默认 squash，合并/部署/发版依当前授权执行。

PR 创建后，若工具提供 attach_artifact，将新 PR 附到当前对话；更新/继续目标 PR 时也附上。参考 PR 不作为本任务产物。

## 独立附件

测试报告是 PR 的标准附件，采用包含离线 HTML、脱敏截图、逐项结果、版本身份和校验表的独立 ZIP，不以正文摘要替代完整报告，也不将报告加入源码提交。

执行 [GitHub PR 附件交付](github-pr-attachments.md)：固定包，核对身份、隐私和 hash。维护者账号提交的 PR 默认发布到本 PR 专用的 GitHub Gist，用带 commit 的 raw 固定链接；逐个链接核验 `200`、类型、大小和 SHA256 后，把真实下载链接、打开说明及 SHA256 写入最新 PR 正文。Gist 核验不过时改走 PR 网页文件选择器上传；外部 PR 按 `PR policy` 必须用 PR 网页附件。网页路线需要已登录的浏览器，不据此改为用户手动上传。

仅本地交付或两条路线都受阻时给 HTML/ZIP 绝对文件链接、hash 和打开说明。受阻不影响其他已获授权的 PR 步骤；正文注明 `Report attachment pending` 及具体原因。已发布但下载校验未完成时注明该阶段，不能写成全部交付完成。没有外部链接时不制造下载入口，除本 PR 专用 Gist 外不为报告新建 Release、仓库或托管。

## 人工交接

给源码/产物身份、当前 loopback URL、对象及建议操作、报告/ZIP、已通过层级和未执行部分。凭证通过私有文件交接。

待人工验收时保留一套最终服务和登录页面，已被替代的 run 不再占用重型资源。再次打开复用同一版本与环境，不重新导出、重装、清空或 fixture。

确认关联 PR 已合并，或用户明确结束验收／任务、要求关闭或清理后，自动按[关闭测试环境](isolation.md#关闭测试环境)停止该任务服务，再按[资源清理](cleanup.md)删除已确认归属的临时数据、依赖、模型缓存及验证副本；保留最终脱敏报告、必要失败证据和清理回执。用户明确要求保留时遵循其范围。开 PR、打包或仅结束一次聊天不等于验收结束。
