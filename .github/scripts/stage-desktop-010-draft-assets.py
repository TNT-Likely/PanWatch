"""One-time staging into the fixed PanWatch Desktop 0.1.0 draft."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlencode
import zipfile

REPO = "TNT-Likely/PanWatch"
BASE = f"repos/{REPO}"
RELEASE = 506415910
TAG = "desktop/0.1.0"
SOURCE = "5f32d3c6bb47f9713cbd4c89bbb174aca191290b"
UPLOAD = f"/repos/{REPO}/releases/{RELEASE}/assets"
BUILD_RUN = 53129023225
WINDOWS_ARTIFACT = 18398925042
WINDOWS_ARCHIVE = "sha256:0f263772af0a8f853f8016d860655d03ecc4726ed7ad7aaf804bd3b9097d2349"
WINDOWS_NAME = "PanWatch-Windows-x64-setup.exe"
WINDOWS_SHA = "sha256:ac00d49f84e60a4eb26b00010b1519f2e9977cf2325e44da1c054e12806f3632"
MAC_NAME = "PanWatch-macOS-arm64.dmg"
MAC_SHA = "sha256:2fc33f3383fd89b75ba96c61fe95715c4f07b266e29d5ab7eed7b52b5064b9d8"
MAC_SIZE = 369343639
PART_SIZE = 12582912
PARTS = {f"preview-stage-010-macos-part-{index:02d}": (
    PART_SIZE if index < 29 else MAC_SIZE - 29 * PART_SIZE
) for index in range(30)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def gh(*args, output=subprocess.PIPE, timeout=45):
    return subprocess.run(["gh", "api", *args], stdout=output, stderr=subprocess.DEVNULL, timeout=timeout)


def api(endpoint, *args):
    result = gh(endpoint, *args)
    require(result.returncode == 0, f"GitHub API request failed for {endpoint}")
    return json.loads(result.stdout) if result.stdout else None


def digest(path):
    with path.open("rb") as source:
        return "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()


def guard():
    release = api(f"{BASE}/releases/{RELEASE}")
    require(release["id"] == RELEASE and release["tag_name"] == TAG
            and release["target_commitish"] == SOURCE
            and release["draft"] is True and release["prerelease"] is True
            and release["upload_url"] == f"https://uploads.github.com{UPLOAD}{{?name,label}}",
            "The exact authorized preview draft is not available for mutation")
    return release


def assets():
    pages = api(f"{BASE}/releases/{RELEASE}/assets?per_page=100", "--paginate", "--slurp")
    return [item for page in pages for item in page]


def find(items, name):
    matches = [asset for asset in items if asset["name"].casefold() == name.casefold()]
    require(len(matches) <= 1 and all(asset["name"] == name for asset in matches),
            f"Conflicting draft asset name: {name}")
    return matches[0] if matches else None


def validate(asset, expected, size=None):
    require(asset["state"] == "uploaded" and asset.get("digest") == expected
            and (size is None or asset["size"] == size), f"Unexpected draft asset bytes: {asset['name']}")
    return asset


def current(name, expected, size=None):
    item = find(assets(), name)
    return validate(item, expected, size) if item else None


def download(endpoint, output, expected, size, *, binary=False):
    for attempt in range(3):
        try:
            with output.open("xb") as stream:
                arguments = ("-H", "Accept: application/octet-stream") if binary else ()
                result = gh(endpoint, *arguments, output=stream, timeout=420)
            if result.returncode == 0 and output.stat().st_size == size and digest(output) == expected:
                return
        except subprocess.TimeoutExpired:
            pass
        output.unlink(missing_ok=True)
        if attempt < 2:
            time.sleep(3)
    raise ValueError(f"Download did not match the expected size and digest: {output.name}")


def upload(path, expected, media_type):
    guard()
    prior = current(path.name, expected, path.stat().st_size)
    if prior:
        return prior
    headers = {
        "Authorization": "Bearer " + os.environ["GH_TOKEN"],
        "Content-Type": media_type,
        "Content-Length": str(path.stat().st_size),
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "PanWatch-Desktop-draft-staging",
    }
    connection = HTTPSConnection("uploads.github.com", timeout=120, blocksize=1024 * 1024)
    try:
        with path.open("rb") as stream:
            connection.request("POST", UPLOAD + "?" + urlencode({"name": path.name}), body=stream, headers=headers)
            response = connection.getresponse()
            status = response.status
            response.read()
    finally:
        connection.close()
    require(status in (201, 422), f"GitHub asset upload returned HTTP {status}: {path.name}")
    guard()
    uploaded = current(path.name, expected, path.stat().st_size)
    require(uploaded is not None, f"Uploaded asset is missing from the guarded draft: {path.name}")
    return uploaded


def stage_windows(work):
    prior = current(WINDOWS_NAME, WINDOWS_SHA)
    if prior:
        return prior
    run = api(f"{BASE}/actions/runs/{BUILD_RUN}")
    require((run["id"], run["head_sha"], run["path"], run["status"], run["conclusion"]) ==
            (BUILD_RUN, SOURCE, ".github/workflows/desktop-macos.yml", "completed", "success"),
            "The fixed paired producer did not succeed")
    artifact = api(f"{BASE}/actions/artifacts/{WINDOWS_ARTIFACT}")
    require(artifact["id"] == WINDOWS_ARTIFACT and artifact["name"] == f"windows-x64-candidate-{SOURCE}"
            and artifact["digest"] == WINDOWS_ARCHIVE and artifact["size_in_bytes"] == 526734417
            and artifact["workflow_run"]["id"] == BUILD_RUN and artifact["workflow_run"]["head_sha"] == SOURCE
            and not artifact["expired"], "The original Windows artifact identity did not match")
    archive = work / "windows-producer.zip"
    download(f"{BASE}/actions/artifacts/{WINDOWS_ARTIFACT}/zip", archive, WINDOWS_ARCHIVE, 526734417)
    installer = work / WINDOWS_NAME
    with zipfile.ZipFile(archive) as zipped:
        matches = [entry for entry in zipped.infolist() if entry.filename == WINDOWS_NAME]
        require(len(matches) == 1 and 0 < matches[0].file_size < 1024**3,
                "Expected exactly one bounded NSIS entry in the verified archive")
        with zipped.open(matches[0]) as source, installer.open("xb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
    require(digest(installer) == WINDOWS_SHA, "Extracted NSIS SHA-256 did not match the verified installer")
    return upload(installer, WINDOWS_SHA, "application/octet-stream")


def stage_macos(work):
    expected_names = set(PARTS)
    deadline = time.monotonic() + 35 * 60
    while True:
        guard()
        listed = assets()
        canonical = find(listed, MAC_NAME)
        if canonical:
            validate(canonical, MAC_SHA, MAC_SIZE)
        parts = {name: find(listed, name) for name in PARTS}
        ready = {}
        for name, asset in parts.items():
            if not asset or asset["state"] != "uploaded" or asset.get("digest") is None:
                continue
            require(asset["size"] == PARTS[name] and re.fullmatch(r"sha256:[a-f0-9]{64}", asset["digest"]),
                    f"Unexpected Mac staging fragment: {name}")
            ready[name] = asset
        if canonical or set(ready) == expected_names:
            break
        require(time.monotonic() < deadline, f"Timed out waiting for Mac fragments ({len(ready)}/30 ready)")
        print(f"Mac fragments ready: {len(ready)}/30", flush=True)
        time.sleep(15)

    if not canonical:
        def retrieve(entry):
            name, asset = entry
            download(f"{BASE}/releases/assets/{asset['id']}", work / name,
                     asset["digest"], PARTS[name], binary=True)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(retrieve, ready.items()))
        dmg = work / MAC_NAME
        with dmg.open("xb") as output:
            for name in PARTS:
                with (work / name).open("rb") as source:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
        require(dmg.stat().st_size == MAC_SIZE and digest(dmg) == MAC_SHA,
                "Reassembled signed DMG did not match the pinned size and SHA-256")
        canonical = upload(dmg, MAC_SHA, "application/x-apple-diskimage")

    for name, original in ready.items():
        guard()
        listed = assets()
        validate(find(listed, MAC_NAME), MAC_SHA, MAC_SIZE)
        live = find(listed, name)
        if live:
            require(live["id"] == original["id"] and live["digest"] == original["digest"]
                    and live["size"] == PARTS[name] and live["state"] == "uploaded",
                    f"Refusing to remove a replaced staging fragment: {name}")
            api(f"{BASE}/releases/assets/{live['id']}", "-X", "DELETE")
    guard()
    result = current(MAC_NAME, MAC_SHA, MAC_SIZE)
    require(result is not None, "The canonical Mac asset could not be confirmed after fragment cleanup")
    return result


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY"] == REPO, "This helper is restricted to PanWatch")
    require(os.environ["GITHUB_REF"] == "refs/heads/test/desktop-010-draft-upload",
            "This helper is restricted to the staging branch")
    guard()
    with TemporaryDirectory(prefix="preview-draft-", dir=os.environ["RUNNER_TEMP"]) as directory:
        action = {"windows": stage_windows, "macos": stage_macos}[sys.argv[1]]
        asset = action(Path(directory))
        print(f"Verified private draft asset {asset['id']}: {asset['name']} {asset['digest']} ({asset['size']} bytes)")
