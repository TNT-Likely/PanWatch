"""Download Microsoft Windows evaluation media from the publisher with exact identity checks."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.request import Request, urlopen

MEDIA = {
    "19044.1288.211006-0501.21h2_release_svc_refresh_CLIENT_LTSC_EVAL_x64FRE_en-us.iso":
        (4898582528, "e4ab2e3535be5748252a8d5d57539a6e59be8d6726345ee10e7afd2cb89fefb5"),
    "26100.1742.240906-0331.ge_release_svc_refresh_CLIENT_LTSC_EVAL_x64FRE_en-us.iso":
        (5112850432, "67cec5865eaa037a72ddc633a717a10a2bed50778862267223ddb9c60ef5da68"),
}

CHUNK = 32 << 20
BLOCK = 1 << 20


def read_extent(url, destination, first):
    size, _ = MEDIA[url.rsplit("/", 1)[1]]
    last = min(size, first + CHUNK) - 1
    expected = f"bytes {first}-{last}/{size}"
    request = Request(url, headers={"Range": f"bytes={first}-{last}", "Accept-Encoding": "identity"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                if response.status != 206 or response.headers.get("Content-Range") != expected:
                    raise RuntimeError("The Microsoft endpoint did not honor the requested interval")
                start = first
                while start <= last:
                    block = response.read(min(BLOCK, last + 1 - start))
                    if not block:
                        raise EOFError("Truncated Microsoft setup image")
                    written = os.pwrite(destination, block, start)
                    if written != len(block):
                        raise RuntimeError("Incomplete local image write")
                    start += written
                if response.read(1):
                    raise RuntimeError("Unexpected extra Microsoft media bytes")
            return
        except (EOFError, OSError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def download(url, output):
    if not url.startswith("https://software-static.download.prss.microsoft.com/dbazure/") or output.exists():
        raise ValueError("Expected the official Microsoft source and a fresh destination")
    size, checksum = MEDIA[url.rsplit("/", 1)[1]]
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        archive = Path(temp) / "iso"
        with archive.open("xb") as raw, ThreadPoolExecutor(max_workers=6) as pool:
            descriptor = raw.fileno()
            pieces = range(0, size, CHUNK)
            for number, _ in enumerate(pool.map(lambda pos: read_extent(url, descriptor, pos), pieces), 1):
                if number % 24 == 0:
                    print(f"Fetched {number} of {len(pieces)} Microsoft image chunks", flush=True)
            os.fsync(descriptor)
        with archive.open("rb") as saved:
            if archive.stat().st_size != size or file_digest(saved, "sha256").hexdigest() != checksum:
                raise ValueError("Downloaded image differs from Microsoft's Windows evaluation hash")
        archive.rename(output)


if __name__ == "__main__":
    download(sys.argv[1], Path(sys.argv[2]))
