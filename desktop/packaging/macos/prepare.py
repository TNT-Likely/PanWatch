#!/usr/bin/env python3
"""Prepare pinned Apple Silicon inputs for the shared desktop freezer."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[2]
LOCK_FILE = HERE / "runtime-lock.json"
LOCK = json.loads(LOCK_FILE.read_text())
REQUIREMENTS = HERE / "requirements-resolved.txt"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(record: dict, cache: Path, offline: bool) -> Path:
    destination = cache / record["filename"]

    def verify(path: Path) -> None:
        if ((record.get("bytes") is not None and path.stat().st_size != record["bytes"])
                or sha256(path) != record["sha256"]):
            raise ValueError(f"SHA-256 or file size mismatch: {path}")

    if destination.is_file():
        verify(destination)
        return destination
    if offline:
        raise FileNotFoundError(f"Missing from the offline cache: {destination}")

    with tempfile.NamedTemporaryFile(prefix=".download-", dir=cache, delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        subprocess.run(
            ["/usr/bin/curl", "--proto", "=https", "--proto-redir", "=https", "--fail", "--silent",
             "--show-error", "--location", "--retry", "2", "--output", str(pending), record["url"]],
            check=True,
        )
        verify(pending)
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)
    return destination


def verify_mach_o(path: Path) -> str:
    subprocess.run(["/usr/bin/lipo", str(path), "-verify_arch", "arm64"], check=True)
    result = subprocess.check_output(
        ["/usr/bin/otool", "-arch", "arm64", "-l", str(path)], text=True,
    )
    for section in result.split("Load command "):
        match = None
        if re.search(r"(?m)^\s*cmd LC_BUILD_VERSION\s*$", section):
            match = re.search(r"(?m)^\s*minos ([0-9.]+)\s*$", section)
        elif re.search(r"(?m)^\s*cmd LC_VERSION_MIN_MACOSX\s*$", section):
            match = re.search(r"(?m)^\s*version ([0-9.]+)\s*$", section)
        if match:
            version = match.group(1)
            components = tuple(map(int, version.split(".")))
            if (components + (0, 0, 0))[:3] <= (14, 0, 0):
                return version
            raise ValueError(f"{path.name} requires macOS {version}; expected {LOCK['deployment_target']} or lower")
    raise ValueError(f"Missing macOS deployment version in {path}")


def validate_python(python: Path) -> dict:
    data = subprocess.check_output([str(python), "-c", """
import importlib.metadata as metadata
import json
import meteorjson.meteorjson
import platform

print(json.dumps({
    'version': platform.python_version(),
    'implementation': platform.python_implementation(),
    'machine': platform.machine(),
    'packages': {dist.metadata['Name'].lower(): dist.version for dist in metadata.distributions()},
    'tradingagents': json.loads(metadata.distribution('tradingagents').read_text('direct_url.json') or '{}'),
    'meteorjson': meteorjson.meteorjson.__file__,
}))
"""], text=True)
    found = json.loads(data)
    if (found["version"] != LOCK["python"] or found["machine"] != "arm64"
            or found["implementation"] != "CPython"):
        raise ValueError(f"The staging interpreter must be CPython {LOCK['python']} on arm64")
    packages = {re.sub(r"[-_.]+", "-", name): version for name, version in found["packages"].items()}
    for requirement in REQUIREMENTS.read_text().splitlines():
        if "==" in requirement:
            package, version = requirement.split("==", 1)
            normalized = re.sub(r"[-_.]+", "-", package.lower())
            actual = packages.get(normalized)
            if actual != version:
                raise ValueError(f"Unexpected build dependency {package}: {actual}; expected {version}")
        elif requirement.startswith("tradingagents @ git+"):
            url, commit = requirement.removeprefix("tradingagents @ git+").rsplit("@", 1)
            if (found["tradingagents"].get("url") != url or
                    found["tradingagents"].get("vcs_info", {}).get("commit_id") != commit):
                raise ValueError("TradingAgents source commit does not match the macOS lock")
    return {
        "version": found["version"],
        "packages": dict(sorted(found["packages"].items())),
        "meteorjson_minimum": verify_mach_o(Path(found["meteorjson"])),
        "tradingagents": found["tradingagents"]["vcs_info"]["commit_id"],
    }


def create_python(output: Path, cache: Path, offline: bool) -> Path:
    target = output / "venv"
    if target.exists():
        raise FileExistsError(f"Use an empty build directory or explicitly reuse {target / 'bin/python'}")
    for executable, expected in (("uv", LOCK["uv"]), ("rustc", LOCK["rust"])):
        version = subprocess.check_output([executable, "--version"], text=True).split()[1]
        if version != expected:
            raise ValueError(f"Use {executable} {expected} for a fresh macOS build; found {version}")
    source = download(LOCK["meteorjson_source"], cache, offline)
    resolved = output / "build-requirements.txt"
    requirements = REQUIREMENTS.read_text().replace("meteorjson==3.13.0", f"meteorjson @ {source.as_uri()}")
    for line in (REPOSITORY / "requirements-runtime.txt").read_text().splitlines():
        if line.startswith("-e ./packages/"):
            requirements += line + "\n"
    resolved.write_text(requirements)
    constraints = output / "build-constraints.txt"
    constraints.write_text(f"maturin=={LOCK['maturin']}\n")
    uv = ["uv", "--offline"] if offline else ["uv"]
    environment = {
        **os.environ,
        "MACOSX_DEPLOYMENT_TARGET": LOCK["deployment_target"],
        "CARGO_TARGET_DIR": str(output / "meteorjson-target"),
        "UV_CACHE_DIR": str(cache / "uv"),
    }
    python = target / "bin/python"
    subprocess.run([*uv, "venv", "--python", LOCK["python"], str(target)], env=environment, check=True)
    subprocess.run(
        [*uv, "pip", "sync", "--python", str(python), "--build-constraints", str(constraints), str(resolved)],
        cwd=REPOSITORY, env=environment, check=True,
    )
    return python


def unpack_conda_member(python: Path, archive: zipfile.ZipFile, prefix: str) -> tarfile.TarFile:
    member, = [name for name in archive.namelist() if name.startswith(prefix) and name.endswith(".tar.zst")]
    unpacked = subprocess.run(
        [str(python), "-c", "import shutil, sys, zstandard; "
         "shutil.copyfileobj(zstandard.ZstdDecompressor().stream_reader(sys.stdin.buffer), sys.stdout.buffer)"],
        input=archive.read(member), capture_output=True, check=True,
    )
    return tarfile.open(fileobj=io.BytesIO(unpacked.stdout), mode="r:")


def stage_conda(python: Path, record: dict, destination: Path, cache: Path, offline: bool) -> None:
    packages = set(record["libraries"])
    with zipfile.ZipFile(download(record, cache, offline)) as archive:
        with unpack_conda_member(python, archive, "pkg-") as library_tar:
            for member in library_tar:
                path = PurePosixPath(member.name)
                if path.parent != PurePosixPath("lib") or path.name not in packages:
                    continue
                target = destination / path.name
                if member.issym():
                    link = PurePosixPath(member.linkname)
                    if link.parent != PurePosixPath(".") or ".." in link.parts:
                        raise ValueError(f"Unexpected native library symlink: {path} -> {link}")
                    target.symlink_to(link)
                elif member.isfile():
                    with library_tar.extractfile(member) as stream, target.open("xb") as output:
                        shutil.copyfileobj(stream, output)
                else:
                    raise ValueError(f"Unexpected native library type: {path}")
                packages.remove(path.name)
        if packages:
            raise ValueError(f"Missing libraries from {record['name']}: {sorted(packages)}")

        with unpack_conda_member(python, archive, "info-") as info_tar:
            for member in info_tar:
                path = PurePosixPath(member.name)
                if path.parts[:2] != ("info", "licenses") or ".." in path.parts or not member.isfile():
                    continue
                target = destination.joinpath("licenses", record["name"], *path.parts[2:])
                target.parent.mkdir(parents=True, exist_ok=True)
                with info_tar.extractfile(member) as stream, target.open("xb") as output:
                    shutil.copyfileobj(stream, output)


def stage_assets(python: Path, frontend: Path, assets: Path, cache: Path, offline: bool) -> dict:
    shutil.copytree(frontend, assets / "static", ignore=shutil.ignore_patterns(".DS_Store", "m0-frontend-sha256.txt"))
    for directory in ("browsers", "fonts", "native"):
        (assets / directory).mkdir()

    browsers = {}
    for record in LOCK["browsers"]:
        target = assets / "browsers" / record["directory"]
        archive = download(record, cache, offline)
        subprocess.run(["/usr/bin/ditto", "-x", "-k", str(archive), str(target)], check=True)
        executable = target / record["binary"]
        browsers[record["directory"]] = verify_mach_o(executable)
        if not os.access(executable, os.X_OK):
            raise ValueError(f"Expected an executable: {executable}")
        (target / "INSTALLATION_COMPLETE").touch()

    for record in LOCK["fonts"]:
        shutil.copyfile(download(record, cache, offline), assets / "fonts" / record["filename"])

    native = assets / "native"
    for record in LOCK["native_packages"]:
        stage_conda(python, record, native, cache, offline)
    libraries = {}
    for library in sorted(native.glob("*.dylib")):
        resolved = library.resolve(strict=True)
        if resolved.parent != native:
            raise ValueError(f"Native library link escapes its staging directory: {library}")
        if library == resolved:
            libraries[library.name] = verify_mach_o(library)
    return {"browser_minimums": browsers, "native_library_minimums": libraries}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend-dist", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True, help="Cache of verified upstream archives")
    parser.add_argument("--use-python", type=Path, help="Reuse an arm64 build interpreter after validating its lock")
    parser.add_argument("--offline", action="store_true", help="Do not download missing inputs")
    options = parser.parse_args()
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.error("Run this preparation on Apple Silicon macOS")
    frontend = options.frontend_dist.resolve()
    if not (frontend / "index.html").is_file():
        parser.error("--frontend-dist requires the compiled PanWatch index.html")
    output, cache = options.output.resolve(), options.cache.resolve()
    if output.is_relative_to(REPOSITORY) or cache.is_relative_to(REPOSITORY):
        parser.error("Stage build inputs outside of the checkout")
    devssd = Path("/Volumes/DevSSD")
    if (devssd / ".devssd-anchor").is_file() and not output.is_relative_to(devssd / "temp"):
        parser.error("Stage macOS build inputs under /Volumes/DevSSD/temp when the drive is online")
    if (output / "assets").exists():
        parser.error("The output already contains a staged candidate")
    output.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)

    python = options.use_python.absolute() if options.use_python else create_python(output, cache, options.offline)
    environment = validate_python(python)
    with tempfile.TemporaryDirectory(prefix=".macos-assets-", dir=output) as temporary:
        assets = Path(temporary) / "assets"
        evidence = stage_assets(python, frontend, assets, cache, options.offline)
        assets.rename(output / "assets")
    manifest = {
        "python": environment,
        "deployment_target": LOCK["deployment_target"],
        "lock_sha256": sha256(LOCK_FILE),
        "python_resolution_sha256": sha256(REQUIREMENTS),
        **evidence,
    }
    (output / "asset-inputs.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"assets": str(output / "assets"), "python": str(python)}, indent=2))


if __name__ == "__main__":
    main()
