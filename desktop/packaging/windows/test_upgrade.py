"""Exercise the NSIS post-install hook between editions on a disposable Windows runner."""

import hashlib
from pathlib import Path
import sys


def inventory(root: Path) -> tuple[Path, bytes]:
    # A prior UI can use different capitalization for a path still shipped today.
    files = {
        "INDEX.HTML": (root / "static/index.html").read_bytes(),
        "index.html": b"old index",
        "upgrade-probe/edited.js": b"old",
        "upgrade-probe/obsolete/chunk.js": b"old",
    }
    data = "".join(
        f"{hashlib.sha256(contents).hexdigest()}  {name}\n" for name, contents in files.items()
    ).encode()
    return root / "ui-manifests" / f"{hashlib.sha256(data).hexdigest()}.sha256", data


def probe(root: Path, action: str) -> None:
    folder = root / "static/upgrade-probe"
    manifest, data = inventory(root)
    if action == "prepare":
        folder.mkdir()
        (folder / "obsolete").mkdir()
        (folder / "obsolete/chunk.js").write_bytes(b"old")
        (folder / "edited.js").write_bytes(b"new")
        (folder / "untracked.css").write_bytes(b"custom")
        with manifest.open("xb") as output:
            output.write(data)
    elif action == "check":
        assert not (folder / "obsolete").exists(), "Obsolete asset survived the upgrade"
        assert not manifest.exists(), "Completed inventory not retired"
        for name, expected in (("edited.js", b"new"), ("untracked.css", b"custom")):
            path = folder / name
            assert path.read_bytes() == expected
            path.unlink()
        folder.rmdir()
        print("Verified obsolete UI cleanup and preservation of current, edited and untracked assets")
    else:
        raise ValueError("Unknown upgrade probe action")


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2])
