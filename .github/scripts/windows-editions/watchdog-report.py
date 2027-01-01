#!/usr/bin/env python3
"""Extract bounded, allowlisted Windows watchdog snapshots from COM2."""

import argparse
import base64
import binascii
import collections
import json
from pathlib import Path
import re


WINDOW = re.compile(r"(?:chooser|panwatch|other):(?:visible|hidden):(?:foreground|background)")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def small_count(value):
    return type(value) is int and 0 <= value <= 64


def optional_status(value):
    return value is None or (type(value) is int and (value == 0 or 100 <= value <= 599))


def decode(payload):
    try:
        row = json.loads(base64.b64decode(payload, validate=True))
        if (not isinstance(row, dict)
            or set(row) != {"utc", "stage", "launcher_count", "backend_count", "windows", "loopback_listeners",
                            "launcher_root_status", "launcher_health_without_session_status"}
            or not UTC.fullmatch(row["utc"])
            or not re.fullmatch(r"[a-z0-9-]{1,72}", row["stage"])
            or not small_count(row["launcher_count"]) or not small_count(row["backend_count"])
            or not isinstance(row["windows"], list) or len(row["windows"]) > 12
            or not all(WINDOW.fullmatch(window) for window in row["windows"])
            or not isinstance(row["loopback_listeners"], dict)
            or row["loopback_listeners"].keys() != {"launcher", "backend"}
            or not all(small_count(count) for count in row["loopback_listeners"].values())
            or not optional_status(row["launcher_root_status"])
            or not optional_status(row["launcher_health_without_session_status"])):
            return None
        return row
    except (ValueError, TypeError, KeyError, binascii.Error):
        return None


def report(serial, manifest, output):
    run = json.loads(manifest.read_bytes())["run"]
    if not re.fullmatch(r"[a-f0-9]{32}", run):
        raise ValueError("Invalid watchdog run identity")
    if not serial.exists():
        return
    lookup = re.compile(rb"PANWATCH_WATCHDOG1 " + run.encode() + rb" ([0-9]{1,5}) ([A-Za-z0-9+=/]{1,4096})")
    tail, last, total = collections.deque(maxlen=45), -1, 0
    with serial.open("rb") as source:
        for line in source:
            match = lookup.fullmatch(line.strip())
            if not match or int(match[1]) <= last:
                continue
            row = decode(match[2])
            if row is None:
                continue
            last = int(match[1])
            total += 1
            tail.append({"sequence": last, **row})
    if total:
        output.write_text(json.dumps({"run": run, "samples": total, "latest": list(tail)}, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report(args.serial, args.manifest, args.output)
