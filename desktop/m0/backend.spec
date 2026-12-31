import os
from pathlib import Path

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
for package in ("playwright", "py_mini_racer", "tradingagents"):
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
    module_collection_mode={"apprise.plugins": "pyz+py", "apprise.attachment": "pyz+py"},
)
executable = EXE(PYZ(analysis.pure), analysis.scripts, [], exclude_binaries=True,
                 name="panwatch-m0", console=True, upx=False)
bundle = COLLECT(executable, analysis.binaries, analysis.datas, name="panwatch-m0", upx=False)
