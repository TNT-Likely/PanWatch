"""Select Microsoft's signed no-prompt EFI image in the pinned QA ISO."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

SOURCE_SHA256 = "67cec5865eaa037a72ddc633a717a10a2bed50778862267223ddb9c60ef5da68"
BOOTABLE_SHA256 = "07b76cafe7ad00879a83bfefb34f12cb72e0fea29b2824b3a180f13764ccc07b"
BLOCK = 2048
MEDIA_SIZE = 5112850432


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    source, target, evidence = map(Path, sys.argv[1:])
    if target.exists() or source.stat().st_size != MEDIA_SIZE or digest(source) != SOURCE_SHA256:
        raise SystemExit("Original Microsoft ISO size or SHA-256 mismatch, or target already exists")
    boot = "/efi/microsoft/boot"
    for name in ("efisys.bin", "efisys_noprompt.bin", "cdboot_noprompt.efi"):
        subprocess.run(
            ["xorriso", "-osirrox", "on", "-indev", source, "-extract", f"{boot}/{name}", target.parent / name],
            check=True,
        )
    original = (target.parent / "efisys.bin").read_bytes()
    replacement = (target.parent / "efisys_noprompt.bin").read_bytes()
    loader = (target.parent / "cdboot_noprompt.efi").read_bytes()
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
    if actual != BOOTABLE_SHA256:
        raise SystemExit(f"Derived media does not match the previously verified single-extent copy: {actual}")
    evidence.write_text(json.dumps({
        "source_iso_sha256": SOURCE_SHA256,
        "bootable_qa_iso_sha256": actual,
        "replacement_source": "Microsoft's alternate signed setup loader from the identical ISO",
        "changed_extent": {"offset": offset, "bytes": len(replacement)},
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
