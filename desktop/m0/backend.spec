import os
from pathlib import Path

from PyInstaller.archive.writers import ZlibArchiveWriter
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata


project = Path(SPECPATH).resolve().parents[1]
assets = Path(os.environ["PANWATCH_M0_ASSETS"]).resolve()
data = [(str(assets / "static"), "static")]
for directory in ("calendars", "definitions"):
    destination = f"src/platform/markets/{directory}"
    data.append((str(project / destination), destination))

data += collect_data_files("weasyprint")
data += collect_data_files("apprise", includes=["assets/**", "i18n/**"])
# AkShare opens this calendar during import, including for the stock catalog.
data += collect_data_files("akshare.data", includes=["calendar.json"])
for package in ("langgraph", "langchain-core", "tradingagents", "mini-racer"):
    data += copy_metadata(package)

binaries = []
imports = ["sqlalchemy.dialects.sqlite", "sqlalchemy.dialects.sqlite.aiosqlite"]
imports.append("akshare.data")
imports += collect_submodules("uvicorn")
# Apprise lists these directories on disk before importing the discovered modules.
imports += [f"apprise.plugins.{name}" for name in ("bark", "dingtalk", "discord", "lark", "pushover")]
imports += collect_submodules("apprise.attachment")
# ReportLab loads barcode widgets dynamically when the PDF fallback imports.
imports += collect_submodules(
    "reportlab.graphics.barcode", filter=lambda module: not module.endswith(".test")
)
# Keep Playwright's Python API and matching JS driver. The pinned Node binary
# and headless browser are provisioned in the workspace on first capture.
data += collect_data_files("playwright", includes=["driver/package/**"], excludes=[
    "driver/package/types/**", "driver/package/*.d.ts", "driver/package/lib/vite/**",
])
data += copy_metadata("playwright")
for package in ("py_mini_racer", "tradingagents"):
    package_data, package_binaries, package_imports = collect_all(package)
    data += package_data
    binaries += package_binaries
    imports += package_imports

analysis = Analysis(
    [str(Path(SPECPATH) / "backend.py")],
    pathex=[str(project), *(str(path) for path in sorted((project / "packages").glob("*/src")))],
    binaries=binaries,
    datas=data,
    hiddenimports=imports,
    excludes=["pytest", "_pytest"],
    module_collection_mode={"apprise.plugins": "pyz+py", "apprise.attachment": "pyz+py"},
)
# PyInstaller's built-in Playwright hook also collects driver/node as a binary.
def included(entry):
    name = entry[0].replace("\\", "/")
    return name not in {"playwright/driver/node", "playwright/driver/node.exe"} and not name.startswith((
        "playwright/driver/package/types/", "playwright/driver/package/lib/vite/",
    ))


analysis.binaries = [item for item in analysis.binaries if included(item)]
analysis.datas = [item for item in analysis.datas if included(item)]

# Keep the standard PYZ format but store each member at zlib level zero. The
# outer DMG/NSIS LZMA stream can then compress repeated Python bytecode across
# module boundaries. This trades more installed bytes for a smaller download.
if not hasattr(ZlibArchiveWriter, "_COMPRESSION_LEVEL"):
    raise RuntimeError("Check the pinned PyInstaller PYZ writer before upgrading")
ZlibArchiveWriter._COMPRESSION_LEVEL = 0
executable = EXE(PYZ(analysis.pure), analysis.scripts, [], exclude_binaries=True,
                 name="panwatch-m0", console=True, upx=False)
bundle = COLLECT(executable, analysis.binaries, analysis.datas, name="panwatch-m0", upx=False)
