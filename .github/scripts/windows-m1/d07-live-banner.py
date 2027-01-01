"""Tap only a uniquely identified live toast on the isolated Windows screen."""

from collections import defaultdict
import csv
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic, sleep

from PIL import Image, ImageOps


def match_title(tsv, title):
    lines = defaultdict(list)
    for row in csv.DictReader(StringIO(tsv), delimiter="\t"):
        if row["level"] == "5" and row["text"].strip():
            key = tuple(row[field] for field in ("block_num", "par_num", "line_num"))
            lines[key].append(row)

    matches = []
    for words in lines.values():
        if " ".join(word["text"].strip() for word in words).casefold() != title.casefold():
            continue
        coordinates = [(int(word["left"]), int(word["top"]),
                        int(word["width"]), int(word["height"])) for word in words]
        matches.append((
            min(left for left, _, _, _ in coordinates),
            min(top for _, top, _, _ in coordinates),
            max(left + width for left, _, width, _ in coordinates),
            max(top + height for _, top, _, height in coordinates),
        ))
    return matches[0] if len(matches) == 1 else None


def click(request, x, y, width, height):
    points = [
        {"type": "abs", "data": {"axis": axis, "value": round(value * 32767 / (size - 1))}}
        for axis, value, size in (("x", x, width), ("y", y, height))
    ]
    request("input-send-event", {"events": points})
    for pressed in (True, False):
        request("input-send-event", {"events": [
            {"type": "btn", "data": {"button": "left", "down": pressed}}
        ]})


def observe(request, private, output, title):
    # A live Windows banner appears in the bottom right. Keep full desktop images private.
    raw = private / "d07-live.ppm"
    image_for_ocr = private / "d07-ocr.png"
    deadline = monotonic() + 32
    while monotonic() < deadline:
        request("screendump", {"filename": str(raw)})
        with Image.open(raw) as frame:
            width, height = frame.size
            left = max(0, width - 580)
            top = max(0, height - 400)
            crop = frame.crop((left, top, width, height))
        grayscale = ImageOps.autocontrast(ImageOps.grayscale(crop))
        grayscale.resize((crop.width * 2, crop.height * 2), Image.Resampling.LANCZOS).save(image_for_ocr)
        recognized = subprocess.run(
            ["tesseract", str(image_for_ocr), "stdout", "--psm", "11", "-l", "eng", "tsv"],
            capture_output=True, text=True, check=True, timeout=3,
        ).stdout
        match = match_title(recognized, title)
        if not match:
            sleep(.2)
            continue
        x0, y0, x1, y1 = (coordinate // 2 for coordinate in match)
        x, y = left + (x0 + x1) // 2, top + (y0 + y1) // 2
        click(request, x, y, width, height)
        screenshot = output / "d07-live-banner-title.png"
        crop.crop((max(0, x0 - 12), max(0, y0 - 20),
                   min(crop.width, x1 + 12), min(crop.height, y1 + 16))).save(screenshot)
        return {"title": title, "unique_bottom_right_match": True, "click_dispatched": True,
                "capture_sha256": sha256(screenshot.read_bytes()).hexdigest()}
    return {"title": title, "unique_bottom_right_match": False, "click_dispatched": False}


def main():
    monitor, private, output, capture = map(Path, sys.argv[1:5])
    run = sys.argv[5]
    if not re.fullmatch(r"[0-9a-f]{32}", run):
        raise ValueError("Invalid bounded synthetic run")
    title = "PanWatch QA D07 " + run[:8]
    spec = spec_from_file_location("qemu_capture", capture)
    driver = module_from_spec(spec)
    spec.loader.exec_module(driver)
    with driver.monitor_connection(monitor) as request:
        receipt = observe(request, private, output, title)
    (output / "d07-live-banner-host.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return 0 if receipt["click_dispatched"] else 1


if __name__ == "__main__":
    sys.exit(main())
