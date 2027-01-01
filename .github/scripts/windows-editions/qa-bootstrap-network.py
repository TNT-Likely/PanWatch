"""Hold the disposable guest's virtual link until the isolated test requests WebView2."""
import json
from pathlib import Path
import socket
import sys
import time


def send(stream, command, arguments=None):
    payload = {"execute": command}
    if arguments is not None:
        payload["arguments"] = arguments
    stream.write(json.dumps(payload).encode() + b"\r\n")
    while True:
        reply = json.loads(stream.readline())
        if "error" in reply:
            raise RuntimeError(f"{command} rejected for disposable guest")
        if "return" in reply:
            return reply["return"]


def change(sock, connect):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(8)
        for _ in range(100):
            try:
                client.connect(str(sock))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.1)
        else:
            raise RuntimeError("No private QEMU control socket")
        with client.makefile("rwb", buffering=0) as stream:
            if "QMP" not in json.loads(stream.readline()):
                raise ValueError("Unrecognized QEMU control protocol")
            send(stream, "qmp_capabilities")
            send(stream, "set_link", {"name": "pweth", "up": connect})
            if not connect:
                send(stream, "cont")


def boot_progress(sock):
    import re
    import subprocess
    import tempfile
    patterns = {
        'firmware': r'\buefi\b|\bedk ii\b|\bboot manager\b|efi shell|press .*esc|boot failed',
        'no-boot': r'no bootable|failed to load|not found|security violation|access denied',
        'installer': r'windows setup|installing windows|setup is starting|getting files ready',
        'setup-error': r"windows (?:cannot|could not|failed)|error code|restart the installation|unattend|answer file|product key|install now",
        'signin': r'panwatchqa|welcome|almost there',
        'oobe': r'region|keyboard|country|privacy|microsoft account|licen[sc]e terms|personal use',
        'network': r'connect to a network|just a moment|checking for updates|online account',
        'desktop': r'recycle bin|type here to search|search the web',
        'recovery': r'repair your pc|recovery|troubleshoot|boot configuration|repairing',
    }
    # Read only the disposable guest's boot state. Never log or retain screens, text or account values.
    with tempfile.TemporaryDirectory(dir=sock.parent/'private') as tmp:
        frame = Path(tmp)/'frame.ppm'
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(str(sock))
            with client.makefile('rwb',buffering=0) as stream:
                if 'QMP' not in json.loads(stream.readline()):
                    raise ValueError("No QMP")
                send(stream,'qmp_capabilities')
                send(stream,'screendump',{'filename':str(frame)})
                blocks=send(stream,'query-blockstats')
        ocr = subprocess.run(['tesseract', str(frame), 'stdout', '--psm', '11'], check=False, capture_output=True,timeout=7)
        frame.unlink(missing_ok=True)
        seen=ocr.stdout.decode('utf-8','ignore').lower()
        summary = [label for label, regex in patterns.items() if re.search(regex,seen)]
        written = sum(int(row['stats']['wr_bytes']) for row in blocks)
        print(f"Boot progress - labels {summary!r}, virtual disk writes {written//(1 << 20)} MiB", flush=True)


if __name__ == "__main__":
    mode = sys.argv[2]
    if mode == "boot-progress":
        boot_progress(Path(sys.argv[1]))
        raise SystemExit(0)
    if mode not in ("isolate-and-boot", "online"):
        raise SystemExit("Use isolate-and-boot or online")
    change(Path(sys.argv[1]), mode == "online")
