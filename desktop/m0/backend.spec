import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata


project = Path(SPECPATH).resolve().parents[1]
assets = Path(os.environ["PANWATCH_M0_ASSETS"]).resolve()
data = [(str(assets / directory), directory) for directory in ("static", "browsers", "fonts", "native")]
for directory in ("calendars", "definitions"):
    destination = f"src/platform/markets/{directory}"
    data.append((str(project / destination), destination))

data += collect_data_files("weasyprint")
for package in ("langgraph", "langchain-core", "tradingagents", "mini-racer"):
    data += copy_metadata(package)

binaries = []
imports = ["sqlalchemy.dialects.sqlite", "sqlalchemy.dialects.sqlite.aiosqlite"]
imports += collect_submodules("uvicorn")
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
)
executable = EXE(PYZ(analysis.pure), analysis.scripts, [], exclude_binaries=True,
                 name="panwatch-m0", console=True, upx=False)
bundle = COLLECT(executable, analysis.binaries, analysis.datas, name="panwatch-m0", upx=False)
