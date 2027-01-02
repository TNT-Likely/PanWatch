# Desktop release channels

[简体中文](README.zh-CN.md)

Run **Desktop candidates** on the approved revision. Use one shared frontend and the same desktop version for macOS arm64 and Windows x64, with both Lite and Full. The desktop version is independent of the compatible server version.

| Channel | Version | GitHub pre-release | Mark as latest |
| --- | --- | --- | --- |
| `preview` (default) | Preview or release candidate | Yes | No |
| `stable` | Final version | No | No |

Both channels use manual downloads. The macOS application and DMG require Developer ID signing, notarization and stapled tickets. Windows installers are unsigned. Disclose this and the WebView2 prerequisite in the release notes.

## Assemble a stable release

1. Collect the four tested installers and their receipts under `candidates/{macos,windows}-{lite,full}`. Check the shared identity and file hashes. Use `--manual-download` when signing the Mac packages.
2. Test installation, workspaces and edition changes. On Windows 11, verify two paths independently. In a multi-version upgrade, check that obsolete UI files disappear. In an upgrade from the previous release, verify the saved workspace and data. Record the actual paths in `windows_11_upgrade.versions` and `windows_11_upgrade.migration_versions` in each Windows installation receipt. A timed-out run supplies no passing evidence.
3. Run the assembly command below. Keep the installer names unchanged. Upload only the four packages, `desktop-release.json` and `SHA256SUMS.txt`. Keep QA files private.

```sh
python3 desktop/packaging/preview.py assemble --channel stable \
  --version "$VERSION" --source-commit "$SHA" --shared-manifest "$SHARED" \
  --candidates "$CANDIDATES" --out "$PAYLOAD" --notes "$NOTES"
```

## Publish and verify

Create a GitHub draft with tag `desktop/$VERSION` pointing to the tested commit. Set `prerelease: false` and `make_latest: "false"` on creation and publication. Check the draft first using the following command without the final line. Read the release ID, peeled tag commit and GitHub release JSON from the repository. Record the actual tag from `releases/latest` immediately before publication and again afterwards.

```sh
python3 desktop/packaging/preview.py verify --channel stable \
  --version "$VERSION" --source-commit "$SHA" --shared-manifest "$SHARED" \
  --payload "$PAYLOAD" --release-id "$ID" --release-json "$SNAPSHOT" --tag-commit "$TAG_SHA" \
  --published --docker-latest-before "$BEFORE" --docker-latest-after "$AFTER"
```

Download all six files anonymously and compare them to the tested payload before switching the website and README links. Keep older release tags and files unchanged.
