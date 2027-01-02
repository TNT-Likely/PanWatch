# 桌面版发布渠道

[English](README.md)

在已确认的提交上运行 **Desktop candidates**。macOS arm64 和 Windows x64 的 Lite、Full 四个安装包共用同一套前端和桌面版本号。桌面版与兼容的服务端独立编号。

| 渠道 | 版本 | GitHub 预发布 | 标记为最新版本 |
| --- | --- | --- | --- |
| `preview`（默认） | 预览版或候选版 | 是 | 否 |
| `stable` | 正式版本号 | 否 | 否 |

两种渠道均手动下载安装。macOS 应用和 DMG 都需要 Developer ID 签名、Apple 公证和票据装订。Windows 安装包未签名，发布说明中应写明这一点和 WebView2 的安装条件。

## 组装正式版

1. 把四个实测安装包和验收记录分别放入 `candidates/{macos,windows}-{lite,full}`，核对共同的构建信息和文件摘要。Mac 签名打包时使用 `--manual-download`。
2. 验证安装、工作区和版本切换。Windows 11 需分别验证两条路径。连续跨版本升级后核对旧界面文件是否清零，从上一版本直接升级后核对原工作区和数据。每份 Windows 安装记录的 `windows_11_upgrade.versions` 与 `windows_11_upgrade.migration_versions` 应填写实际验证的版本序列。超时不可记作通过。
3. 执行下面的组装命令。安装包名称保持不变，只上传四个安装包、`desktop-release.json` 和 `SHA256SUMS.txt`，单独保存验收文件。

```sh
python3 desktop/packaging/preview.py assemble --channel stable \
  --version "$VERSION" --source-commit "$SHA" --shared-manifest "$SHARED" \
  --candidates "$CANDIDATES" --out "$PAYLOAD" --notes "$NOTES"
```

## 发布和复核

创建 GitHub 草稿，标签 `desktop/$VERSION` 指向实测提交。创建和发布都显式设置 `prerelease: false`、`make_latest: "false"`。先去掉下面命令的最后一行校验草稿。发行编号、标签实际指向的提交和发行 JSON 都从仓库读取。公开前后分别读取 `releases/latest` 的真实标签，再用完整命令复核。

```sh
python3 desktop/packaging/preview.py verify --channel stable \
  --version "$VERSION" --source-commit "$SHA" --shared-manifest "$SHARED" \
  --payload "$PAYLOAD" --release-id "$ID" --release-json "$SNAPSHOT" --tag-commit "$TAG_SHA" \
  --published --docker-latest-before "$BEFORE" --docker-latest-after "$AFTER"
```

匿名下载全部六个文件，与验收产物逐一比对后再切换官网和 README 链接。保留旧版标签和发行文件。
