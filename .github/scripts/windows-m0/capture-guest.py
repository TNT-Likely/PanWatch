"""Capture the actual Windows display through the isolated QEMU monitor."""

from pathlib import Path
import json
import socket
import sys

from PIL import Image


def main():
    monitor, output = map(Path, sys.argv[1:])
    ppm = output.with_suffix(".ppm")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(12)
        connection.connect(str(monitor))
        stream = connection.makefile("rwb")
        json.loads(stream.readline())

        def request(name, arguments=None):
            command = {"execute": name}
            if arguments is not None:
                command["arguments"] = arguments
            stream.write(json.dumps(command).encode() + b"\n")
            stream.flush()
            while line := stream.readline():
                message = json.loads(line)
                if "error" in message:
                    raise RuntimeError(message["error"])
                if "return" in message:
                    return message["return"]
            raise EOFError(name)

        request("qmp_capabilities")
        request("screendump", {"filename": str(ppm)})
    with Image.open(ppm) as image:
        image.save(output)
    ppm.unlink()


if __name__ == "__main__":
    main()
