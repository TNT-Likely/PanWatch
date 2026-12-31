"""Stage SHA-256-locked Windows x64 PDF libraries and shared fonts for M0."""
import argparse
import concurrent.futures
import hashlib
import json
from pathlib import Path, PurePosixPath
import struct
import tarfile
import urllib.request
from xml.sax.saxutils import escape

import zstandard


def download(url, target, expected_sha256):
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == expected_sha256:
        return target
    with urllib.request.urlopen(url, timeout=60) as response:
        data = response.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected_sha256:
        raise ValueError(f"{target.name} digest {actual} != {expected_sha256}")
    target.write_bytes(data)
    return target


def extract_package(archive, output, package_name):
    with archive.open("rb") as compressed:
        with zstandard.ZstdDecompressor().stream_reader(compressed) as raw:
            with tarfile.open(fileobj=raw, mode="r|") as package:
                for entry in package:
                    if not entry.isfile():
                        continue
                    entry_path = PurePosixPath(entry.name)
                    if entry_path.parent.as_posix() == "ucrt64/bin" and entry_path.suffix.lower() == ".dll":
                        data = package.extractfile(entry).read()
                        require_x64_dll(data, entry_path.name)
                        write_same(output / "native" / entry_path.name, data)
                    elif entry_path.parts[:3] == ("ucrt64", "share", "licenses"):
                        relative = entry_path.parts[3:]
                        if not relative or ".." in relative:
                            raise ValueError(f"Unexpected license path: {entry.name}")
                        document = (output / "licenses" / package_name).joinpath(*relative)
                        document.parent.mkdir(parents=True, exist_ok=True)
                        write_same(document, package.extractfile(entry).read())


def require_x64_dll(data, name):
    if not data.startswith(b"MZ") or len(data) < 64:
        raise ValueError(f"{name} lacks a PE header")
    offset = struct.unpack_from("<I", data, 0x3C)[0]
    if data[offset:offset + 4] != b"PE\0\0" or struct.unpack_from("<H", data, offset + 4)[0] != 0x8664:
        raise ValueError(f"{name} is not a Windows x64 PE")


def write_same(path, data):
    if path.exists() and path.read_bytes() != data:
        raise ValueError(f"Two packages disagree on {path}")
    path.write_bytes(data)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    lock = json.loads(args.lock.read_text(encoding="utf-8"))
    output = args.output.resolve()
    archives = output / "archives"
    for directory in ("archives", "cache", "fonts", "native", "licenses"):
        (output / directory).mkdir(parents=True, exist_ok=True)

    entries = list(lock["packages"].items())
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        tasks = [
            pool.submit(
                download, lock["repository"] + item["filename"], archives / item["filename"], item["sha256sum"]
            )
            for _, item in entries
        ]
        for (name, _), task in zip(entries, tasks):
            extract_package(task.result(), output, name)

    for font in lock["fonts"]:
        download(font["url"], output / "fonts" / font["filename"], font["sha256"])

    expected = (
        "libgobject-2.0-0.dll",
        "libpango-1.0-0.dll",
        "libpangoft2-1.0-0.dll",
        "libharfbuzz-0.dll",
        "libharfbuzz-subset-0.dll",
        "libfontconfig-1.dll",
    )
    missing = [name for name in expected if not (output / "native" / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing WeasyPrint DLLs: {', '.join(missing)}")

    (output / "fonts.conf").write_text(
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
        '<fontconfig>\n'
        f'<dir>{escape((output / "fonts").as_posix())}</dir>\n'
        f'<cachedir>{escape((output / "cache").as_posix())}</cachedir>\n'
        '</fontconfig>\n',
        encoding="utf-8",
    )

    files = sorted((output / "native").glob("*.dll")) + sorted((output / "fonts").glob("*"))
    evidence = {
        "target": "windows-x86_64",
        "package_count": len(entries),
        "native_dll_count": len(list((output / "native").glob("*.dll"))),
        "resources": {
            path.relative_to(output).as_posix(): {
                "size": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path in files
        },
    }
    (output / "resource-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"Staged {len(entries)} verified archives and {evidence['native_dll_count']} x64 PE DLLs in {output}")


if __name__ == "__main__":
    main()
