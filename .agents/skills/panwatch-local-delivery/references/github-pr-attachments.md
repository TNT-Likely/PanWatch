# 用 GitHub Gist 发布 PR 验收证据

维护者和外部贡献者统一使用命令行。每个 PR 用一个专用的 secret Gist 存放脱敏的离线报告 ZIP、截图和录屏。任何知道链接的人都能读取内容及历史版本。发布前逐项审查，禁止上传凭证、私有路径、数据库、真实业务数据或原始日志。**不打开浏览器上传，不回退到网页附件。**

## 准备

1. 核对目标仓库、分支、PR 编号和当前 head。新 PR 可以先建草稿取得编号。对外部 PR，使用已审查的脚本，切勿向来历不明的 PR 代码提供 GitHub 凭证。上传只在本地执行，CI 只读校验。
2. 按 [报告交付](delivery.md) 核对隔离 run、源码和构建身份、报告内文件和 SHA256。解压验证离线报告。将脱敏 JSON、命令输出和日志摘录放在报告内，ZIP 上限 20 MiB。只将准备发布的文件放入该 run 下的 `publish/`。文件名使用英文字母或数字开头，其余字符限英文字母、数字、点、下划线和连字符。
3. 从仓库根目录执行。使用 Node.js（CI 使用 24）、Git 和已登录 github.com 且有 `gist` 权限的 GitHub CLI。先查 `delivery/gist_id` 和目标 PR 正文。换 run 时用 `--gist <id>` 复用已核实属于当前账号和本 PR 的 Gist。已有他人发布的材料时保留原链接，禁止对他人 Gist 写入。

## 发布并核验

将 `run` 和 `pr` 分别设为本次私有 QA 目录和 PR 编号。以下示例发布一个报告，按需将同目录下的脱敏图片、录屏文件名显式追加到命令末尾。文件名附源码短 SHA，同一提交重跑时再附 run 短 ID。

```sh
report="panwatch-qa-$(git rev-parse --short=8 HEAD).zip"
mkdir -p "$run/publish" &&
test ! -e "$run/publish/$report" &&
(cd "$run/report" && zip -q -r "$run/publish/$report" index.html OPEN.md manifest.json SHA256SUMS evidence) &&
node .agents/skills/panwatch-local-delivery/scripts/publish-gist.cjs \
  --run "$run" --pr "$pr" "$report"
```

[发布脚本](../scripts/publish-gist.cjs) 核对 run 标记、当前 Git 提交和 [PR 规范](../../../../docs/pr-policy.md) 要求的 ZIP 校验。仅接收显式列出的常规文件，最多一个 ZIP，支持 PNG、JPEG、GIF、WebP、MP4、MOV 和 WebM。先人工检查媒体内容和隐私。脚本的自动校验不能代替脱敏。

- 首次发布用 `gh gist create` 创建未列出的 Gist，立即记录 ID。复用时核对账号、可见性和 PR 描述。Git 通过临时克隆推送二进制内容，完成后删除克隆。重复执行复用同内容文件，内容变化必须换文件名。
- 以 Gist 的完整 40 位提交作为 raw 链接的版本。脚本对每个文件进行无凭证 GET，要求直接返回 HTTP 200，核对实际字节数、SHA256 及 PNG 类型。全部通过才输出并保存 `delivery/gist.json`。只有当前命令成功且回执匹配 PR、head 和全部文件时才能使用其中的链接。
- Gist 提交用于固定文件版本。PR head 则写入 `Tested commit:` 和报告 `manifest.json` 的 `base_sha`。推送新代码后重新验收、打包并更新当前报告，保留旧版固定链接的可用性。

## 更新 PR

重新读取最新 PR 正文，保留已有说明和用户编辑。在 `Validation`（精简模板用 `Testing`）更新当前报告链接与唯一对应的 ZIP 哈希，注明源码、构建身份、适用范围、失败和未执行项。发布后通过 API 读回 PR，逐字核对链接、哈希与 head。将 PR URL 和核验回执留在本地 `delivery/`，不要放进 Gist 或源码仓库。

```markdown
### Test report

[Download the offline report](https://gist.githubusercontent.com/<owner>/<gist-id>/raw/<40-hex-revision>/<report>.zip)

Extract the archive and open `index.html`.
ZIP SHA256: <64-hex>
```

涉及可见变化时，在 `Acceptance evidence` 中嵌入同一个 Gist 的对比图。使用回执里的真实链接，独立 ZIP 仍需包含离线证据。

```markdown
| Before | After |
| :---: | :---: |
| ![Before](https://gist.githubusercontent.com/<owner>/<gist-id>/raw/<40-hex-revision>/before-<sha>.png) | ![After](https://gist.githubusercontent.com/<owner>/<gist-id>/raw/<40-hex-revision>/after-<sha>.png) |
```

## 失败处理

- 权限或登录受阻时停止上传，说明具体原因。网络或回下载临时失败时有限重试，使用同一 ID、同一批文件，避免重复创建。已上传但回下载失败时单独标明此阶段，不使用未核验链接。
- 若问题仍在，PR 正文标记 `Gist evidence pending` 并注明原因，保留本地完整包、哈希和回执，继续其余已授权步骤。禁止转用网页、要求用户手工上传或另建 Release、仓库及其他托管。
- 用户要求仅本地交付或禁止上传时遵循本次限制，仅向用户提供本地包及打开说明。不要把本机路径写进 PR。

## 关联 Issue

核对 Issue 的实际需求，再在 PR 正文链接它。仅修复其中一部分时注明本次覆盖范围，完整解决时才使用自动关闭关键词。
