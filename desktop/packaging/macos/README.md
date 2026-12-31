# Prepare macOS desktop build inputs

Run preparation on Apple Silicon with the macOS SDK and command-line developer tools available. A fresh build uses `uv 0.12.17`, `rustc 1.101.0` and CPython 3.11.16. Use `DEVELOPER_DIR` to select Xcode for the build process if the active SDK is unavailable.

Build the shared frontend first. The following command stages its existing `dist`, the offline Playwright browser, the Noto fonts and the Darwin PDF libraries. It creates the Python build environment and checks the minimum macOS version of the staged native binaries.

```sh
python3 desktop/packaging/macos/prepare.py \
  --frontend-dist frontend/dist \
  --output "$BUILD_ROOT" \
  --cache "$DOWNLOAD_CACHE"
```

Use a new output directory for each candidate. On a host with DevSSD attached, allocate build output beneath `/Volumes/DevSSD/temp`. The preparer verifies the cached original archives against the recorded digests before extraction. To reuse an existing ARM64 build environment, add `--use-python /absolute/path/to/venv/bin/python`. Add `--offline` when the original archives and the requested Python environment are available locally.

Pass `$BUILD_ROOT/assets` to `desktop/m0/build_backend.py` with the prepared Python and `MACOSX_DEPLOYMENT_TARGET=14.0`. The `assets` directory contains `static`, `browsers`, `fonts` and `native`. The sibling `asset-inputs.json` records the dependency locks and inspected deployment metadata for candidate validation.
