"""Validate a portable ZIP against the redacted synthetic source baseline."""

from datetime import datetime
import hashlib
import io
import json
import struct
import zipfile
import zlib

from probe import check


# Shared with the Windows M2 host handoff verifier at scratch commit 5bd3630.
def verify_return_payload(path, reference):
    """Allow only the product's two-entry ZIP containing the same synthetic seed bytes."""
    check(path.stat().st_size <= 128 * 1024, "Synthetic portable ZIP exceeds its QA size budget.")
    raw = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive, zipfile.ZipFile(reference) as expected:
        members = archive.infolist()
        check([member.filename for member in members] == ["panwatch.db", "manifest.json"]
                    and not archive.comment, "Portable ZIP envelope differs from the fixture.")
        offset = 0
        entries = {}
        for member in members:
            name = member.filename.encode("ascii")
            maximum = expected.getinfo("panwatch.db").file_size if name == b"panwatch.db" else 4096
            check(member.header_offset == offset and member.flag_bits == 0 and not member.extra
                        and not member.comment and member.compress_type == zipfile.ZIP_DEFLATED
                        and 0 < member.file_size <= maximum, "Unexpected portable ZIP member metadata.")
            header = struct.unpack_from("<4s5H3I2H", raw, offset)
            start = offset + 30 + len(name)
            check(header[0] == b"PK\x03\x04" and header[2] == 0 and header[3] == zipfile.ZIP_DEFLATED
                        and header[6:11] == (member.CRC, member.compress_size, member.file_size, len(name), 0)
                        and raw[offset + 30:start] == name, "Invalid portable ZIP local header.")
            offset = start + member.compress_size
            decoder = zlib.decompressobj(-zlib.MAX_WBITS)
            payload = decoder.decompress(raw[start:offset], member.file_size + 1)
            check(decoder.eof and not decoder.unconsumed_tail and not decoder.unused_data
                        and payload == archive.read(member), "Unexpected data in a portable ZIP payload.")
            entries[member.filename] = payload
        central_size = sum(46 + len(member.filename) for member in members)
        end = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 2, 2, central_size, offset, 0)
        check(archive.start_dir == offset and raw[offset + central_size:] == end,
                    "Unexpected trailing data in the portable ZIP.")

        database = entries["panwatch.db"]
        reference_database = expected.read("panwatch.db")
    # SQLite's 4-byte writer version changes across platforms. Every other byte,
    # including unused pages and the rest of the header, must match the host seed.
    check(len(database) == len(reference_database) and database[:96] == reference_database[:96]
                and database[100:] == reference_database[100:]
                and 3_000_000 <= int.from_bytes(database[96:100], "big") < 4_000_000,
                "Windows SQLite does not match the redacted synthetic seed.")
    manifest = json.loads(entries["manifest.json"])
    expected_fields = {
        "format": "panwatch-portable-backup", "version": 1, "schema_version": 155,
        "created_at": manifest["created_at"],
        "files": {"panwatch.db": {"sha256": hashlib.sha256(database).hexdigest(), "bytes": len(database)}},
        "requires_setup": True, "jobs_paused": True,
    }
    timestamp = datetime.fromisoformat(manifest["created_at"])
    check(timestamp.tzname() == "UTC" and timestamp.isoformat() == manifest["created_at"]
                and entries["manifest.json"] == json.dumps(expected_fields, ensure_ascii=False).encode(),
                "Portable ZIP manifest contains unexpected data.")
