"""Stage the locked Windows x64 PDF runtime and its offline fallback font."""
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


def renderer_libraries(directory):
    """Follow PE imports from the DLLs WeasyPrint opens directly."""
    import pefile

    pending = [
        "libgobject-2.0-0.dll", "libpango-1.0-0.dll", "libpangoft2-1.0-0.dll",
        "libharfbuzz-0.dll", "libharfbuzz-subset-0.dll", "libharfbuzz-vector-0.dll",
        "libfontconfig-1.dll",
    ]
    available = {path.name.lower(): path for path in directory.glob("*.dll")}
    required = set()
    while pending:
        name = pending.pop()
        if name in required:
            continue
        if name not in available:
            raise FileNotFoundError(f"Missing PDF dependency {name}")
        required.add(name)
        with pefile.PE(str(available[name]), fast_load=True) as library:
            library.parse_data_directories(directories=[
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
            ])
            for table in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
                for entry in getattr(library, table, []):
                    dependency = entry.dll.decode("ascii").lower()
                    if dependency in available or dependency.startswith(("lib", "zlib")):
                        pending.append(dependency)
    return [available[name] for name in sorted(required)]


def fallback_characters():
    # GB 2312, common Traditional Chinese (Big5 level 1), punctuation,
    # currency and symbols. Full system families remain the preferred fonts.
    chars = set(range(0x20, 0x100)) | set(range(0x2000, 0x2300)) | set(map(ord, "滙鈦龘"))
    for codec, rows, columns in (
        ("gb2312", range(0xA1, 0xF8), range(0xA1, 0xFF)),
        ("big5", range(0xA1, 0xC7), (*range(0x40, 0x7F), *range(0xA1, 0xFF))),
    ):
        for row in rows:
            for column in columns:
                chars.update(map(ord, bytes((row, column)).decode(codec, errors="ignore")))
    return chars


def stage_fallback_font(archives, fonts):
    from fontTools import subset
    from fontTools.ttLib import TTFont

    options = subset.Options()
    options.hinting = False
    options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14]
    options.layout_features = []
    options.drop_tables.extend(["vhea", "vmtx", "VORG", "BASE"])
    with TTFont(archives / "NotoSansCJKsc-Regular.otf", recalcTimestamp=False) as font:
        subsetter = subset.Subsetter(options)
        subsetter.populate(unicodes=fallback_characters())
        subsetter.subset(font)
        # Preserve the original copyright and SIL OFL metadata. Give the
        # modified font a distinct name so it never shadows an installed Noto.
        family = "PanWatch Sans"
        postscript = "PanWatchSans-Regular"
        for key, value in {1: family, 3: postscript, 4: family, 6: postscript}.items():
            font["name"].setName(value, key, 3, 1, 0x409)
        cff = font["CFF "].cff
        cff.fontNames[0] = postscript
        cff[0].FamilyName = cff[0].FullName = family
        font.save(fonts / f"{postscript}.otf")
        copyright_text = font["name"].getDebugName(0)
    license_text = (archives / "LICENSE").read_text(encoding="utf-8")
    (fonts / "LICENSE").write_text(f"{copyright_text}\n\n{license_text}", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    lock = json.loads(args.lock.read_text(encoding="utf-8"))
    output = args.output.resolve()
    archives = output / "archives"
    archives.mkdir(parents=True, exist_ok=True)
    for directory in ("cache", "fonts", "native"):
        (output / directory).mkdir()

    unpacked = output / "unpacked"
    (unpacked / "native").mkdir(parents=True)
    entries = list(lock["packages"].items())
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        tasks = [
            pool.submit(
                download, lock["repository"] + item["filename"], archives / item["filename"], item["sha256sum"]
            )
            for _, item in entries
        ]
        for (name, _), task in zip(entries, tasks):
            extract_package(task.result(), unpacked, name)
    (unpacked / "licenses").rename(output / "licenses")
    for library in renderer_libraries(unpacked / "native"):
        library.rename(output / "native" / library.name)

    for font in lock["fonts"]:
        download(font["url"], archives / font["filename"], font["sha256"])
    stage_fallback_font(archives, output / "fonts")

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
