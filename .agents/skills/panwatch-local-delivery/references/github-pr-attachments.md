# GitHub PR 测试报告附件

完整交付时按用户已约定的自动 PR 与测试报告附件流程执行。参考 [BeeCount-Cloud PR #119](https://github.com/TNT-Likely/BeeCount-Cloud/pull/119) 的独立 ZIP 交付方式；本说明可独立执行，不依赖 BeeCount 工作区。

## 选择路线

| PR 作者 | 测试报告 ZIP | 前后对比截图 |
|---|---|---|
| 维护者（`.github/pr-policy.json` 的 `qaReport.exemptAuthors`） | 默认 Gist；核验不过时回退 PR 网页附件 | 同一个 Gist；核验不过时回退 PR 图片附件 |
| 其他作者（外部贡献） | 必须用 PR 网页附件 | Gist 或 PR 图片附件 |

Gist 路线全程命令行，不需要已登录的浏览器；链接固定到 commit，任何人可回下载核对。`PR policy` 对修改生产代码的外部 PR 只接受 `https://github.com/user-attachments/files/<id>/<name>.zip` 并校验包内 manifest，Gist 链接不能替代，见 [PR 规范](../../../../docs/pr-policy.md)。

## 发布前准备

核对目标仓库、PR、分支、测试对应的源码 SHA／内容 hash、构建 hash 和 run ID。按 [报告交付](delivery.md) 完成脱敏、解压与清单校验，记录 ZIP 文件名、大小和 SHA256。固定待发布包，发布后不重新生成同名包替换其内容。

## Gist 发布（默认）

1. 核对 `gh auth status` 具备 `gist` 权限。每个 PR 只用一个 Gist：`run/delivery/gist_id` 已有记录时复用，没有记录时先查 PR 正文已有的 Gist 链接，都没有才创建，并把 gist id 立即写入该文件，然后克隆到私有临时目录：

   ```sh
   printf '# PanWatch PR #<N> test materials\n' > README.md
   gh gist create --desc "PanWatch PR #<N> test materials" README.md  # 输出 https://gist.github.com/<owner>/<gist_id>
   gh gist clone <gist_id> gist
   ```

2. 文件名带被测提交的短 SHA：`panwatch-qa-report-<short_sha>.zip`、`before-01-<short_sha>.png`、`after-01-<short_sha>.png`（同一提交重跑时再加 run 短 ID）。已在 PR 正文链接过的文件不覆盖：新报告版本用新文件名并产生新的 Gist commit，旧链接保持不变。
3. 拷入 ZIP 和截图，`git add`、`git commit`、`git push`，用 `git rev-parse HEAD` 取得 `<commit>`，为每个文件构造固定链接：`https://gist.githubusercontent.com/<owner>/<gist_id>/raw/<commit>/<file>`。
4. 逐个链接核验。Gist 的大小上限未知，任何一项不过都不发布该链接，按 [失败边界](#失败边界) 处理：
   - HEAD：`curl -fsSI "<url>"` 返回 `200`；
   - 类型与大小：`content-type` 为 `application/zip`（ZIP）或 `image/png`（截图），`content-length` 等于本地文件大小；
   - 内容：下载一次 `curl -fsSL "<url>" | shasum -a 256`，与本地 SHA256 一致，ZIP 可读取。

Gist 默认 secret：不公开列出，但知道链接即可访问，内容仍须脱敏。

## PR 网页附件上传（回退／外部 PR 必需）

1. 核对当前工具能力及 [GitHub 官方附件说明](https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/attaching-files) 的类型与大小限制，不硬编码上限。CLI/API 不支持 ZIP 时检查网页文件选择入口，不据此改为用户手动上传。
2. 阅读当前浏览器工具说明，使用支持文件选择的已可用浏览器打开目标 PR。核对实际登录账号和写权限，复用已有登录。需要登录时由用户完成登录，登录后继续已有流程，无需重新询问附件授权。
3. 使用 PR 正文或评论编辑器的「Attach files / Add files / 附加文件」控件，通过工具提供的文件选择器上传本地 ZIP。工具支持文件选择事件时先监听，再点击实际上传控件，设置已核验的 ZIP 路径。不读取 cookie、会话或调用内部上传接口代替网页操作。
4. 等待上传提示变成真实的 GitHub 附件 Markdown 链接并记录，无需另发评论；若使用评论编辑器准备附件，正文发布后仅清空本次临时上传草稿，保留用户已有草稿。

## 写入 PR 正文

1. 重新读取最新 PR 正文，保留已有说明和用户编辑，在 `Validation` 内增加或更新 `Test report` 小节，包含 ZIP 下载链接、解压打开 `index.html` 的说明、测试对应的源码／产物身份、ZIP SHA256，以及失败和未执行范围；截图按 [前后对比截图](#前后对比截图) 嵌入。已有同一版本的链接时复用并核验，避免重复上传或评论。
2. 发布后检查实际渲染的正文，确认链接与已核验的链接逐字一致；网页附件路线从已发布链接回下载至新的私有临时目录，对比文件大小和 SHA256，检查 ZIP 可读取。
3. 记录 PR URL、下载链接、文件名、对应源码／构建身份、各步核验结果和交付截图。回执放在 `run/delivery/`，不进入已发布的包或 Gist；清理本地 Gist clone 目录。

正文示例（替换所有示意值后再发布）：

```markdown
### Test report

[Download the test report (ZIP)](<verified Gist raw link or attachment URL>)

Extract the archive and open `index.html` for scenario results, screenshots,
data comparisons, retained failures and untested paths.

Tested source: `<commit SHA / content hash>`; frontend build: `<build hash>`.
ZIP SHA256: `<verified SHA256>`.
```

Gist 路线以链接逐项核验通过、正文已发布且链接一致作为交付完成的证据。网页附件路线取得 URL 只证明上传阶段完成，以正文已发布、链接可访问、回下载文件大小与 SHA256 一致且 ZIP 可读取作为交付完成的证据。

## 失败边界

- Gist 路线：`gist` 权限缺失或推送被拒时改走 PR 网页附件上传；任一项核验不过（非 `200`、类型／大小不符、SHA256 不一致）时有限重试实际失败的环节，仍不过的文件不发布其链接，同样改走网页附件。回执记录失败阶段和原因；外部 PR 的报告 ZIP 只走网页附件。
- 网站拒绝、浏览器能力缺失、登录或权限受阻时，记录具体失败阶段和原因；其他可执行的 PR 步骤继续完成，正文注明 `Report attachment pending`，交付同一完整本地包。安全或权限拦截时停止该操作，不换工具绕过拦截。
- 网页附件下载失败先确认链接已写入并发布，有限重试实际失败的环节；避免重新上传同一个包。已上传但无法回下载时分别记录「已上传」和「下载校验未完成」，不能声称全流程通过。
- 用户明确要求仅本地或不上传时遵循限制，提供本地包及打开说明；不将本机绝对路径伪装为公共链接。
- 除本 PR 专用的 Gist 外，不为存放报告新建 Release、仓库或其他托管，不扩大为合并、部署或发版。

## 关联 Issue

核对 Issue 的实际需求，再在 PR 正文链接它。仅修复其中一部分时注明本次覆盖范围；完整解决时才使用自动关闭关键词。

## 前后对比截图

截图先按隐私规则脱敏，再按 [Gist 发布](#gist-发布默认) 的同一流程核验（`content-type` 应为 `image/png`），与报告 ZIP 放在同一个 Gist。在 PR 正文 `Acceptance evidence` 用 Markdown 并排表格嵌入固定链接：

```markdown
| Before | After |
| :---: | :---: |
| ![Before](https://gist.githubusercontent.com/<owner>/<gist_id>/raw/<commit>/before-01-<short_sha>.png) | ![After](https://gist.githubusercontent.com/<owner>/<gist_id>/raw/<commit>/after-01-<short_sha>.png) |
```

不用 Gist 的截图改用 PR 编辑器的图片附件链接，同样逐张核验。前后对比截图是 PR 正文的直观预览，不能替代离线 QA 报告 ZIP。
