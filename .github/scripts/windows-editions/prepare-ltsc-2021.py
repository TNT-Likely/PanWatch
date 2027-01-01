"""Select Microsoft's signed no-prompt EFI image in the pinned QA ISO."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import sys

# Microsoft Windows10Enterprise21H2HashValues.pdf, US LTSC evaluation x64, 19044.1288.
SOURCE_SHA256 = "e4ab2e3535be5748252a8d5d57539a6e59be8d6726345ee10e7afd2cb89fefb5"
BLOCK = 2048
MEDIA_SIZE = 4898582528


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    source, target, evidence, mounted = map(Path, sys.argv[1:])
    if target.exists() or source.stat().st_size != MEDIA_SIZE or digest(source) != SOURCE_SHA256:
        raise SystemExit("Original Microsoft ISO size or SHA-256 mismatch, or target already exists")
    boot = mounted / "efi/microsoft/boot"
    original = (boot / "efisys.bin").read_bytes()
    replacement = (boot / "efisys_noprompt.bin").read_bytes()
    loader = (boot / "cdboot_noprompt.efi").read_bytes()
    if len(original) != 1474560 or len(replacement) != len(original) or not loader.startswith(b"MZ") or loader not in replacement:
        raise SystemExit("Missing the original Microsoft-signed alternate EFI boot image")
    with source.open("rb") as media:
        media.seek(17 * BLOCK)
        descriptor = media.read(BLOCK)
        if not descriptor.startswith(b"\0CD001\1EL TORITO SPECIFICATION"):
            raise SystemExit("Unexpected El Torito descriptor")
        media.seek(struct.unpack_from("<I", descriptor, 71)[0] * BLOCK)
        table = media.read(BLOCK)
        if table[30:32] != b"\x55\xaa" or sum(struct.unpack("<16H", table[:32])) & 0xffff:
            raise SystemExit("Invalid El Torito catalog")
        if table[64:68] != b"\x91\xef\x01\x00" or table[96:98] != b"\x88\x00":
            raise SystemExit("Missing the pinned UEFI catalog entry")
        offset = struct.unpack_from("<I", table, 104)[0] * BLOCK
        media.seek(offset)
        if media.read(len(original)) != original:
            raise SystemExit("Unexpected contents in the original EFI image")
    shutil.copyfile(source, target)
    with target.open("r+b") as media:
        media.seek(offset)
        media.write(replacement)
        media.flush()
        os.fsync(media.fileno())
    actual = digest(target)
    if actual == SOURCE_SHA256:
        raise SystemExit("No alternate signed boot image was selected")
    evidence.write_text(json.dumps({
        "edition": "Windows 10 Enterprise LTSC 2021 evaluation x64 (runtime bootstrap fixture only)",
        "source_iso_sha256": SOURCE_SHA256,
        "bootable_qa_iso_sha256": actual,
        "replacement_source": "Microsoft's alternate signed setup loader from the identical ISO",
        "changed_extent": {"offset": offset, "bytes": len(replacement)},
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
