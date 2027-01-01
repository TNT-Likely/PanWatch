#!/usr/bin/env python3
"""Retrieve only the required files from one exact desktop build on GitHub Actions."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import zipfile


WORKFLOW = ".github/workflows/desktop-macos.yml"
WINDOWS = {
    f"windows-{edition}/{filename}"
    for edition in ("lite", "full")
    for filename in (f"PanWatch-{edition.title()}-Windows-x64-setup.exe", "windows-candidate.json", "identity.json")
}
ARTIFACT_NAMES = {"shared": "desktop-frontend", "windows": "windows-x64-candidate"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def api(endpoint, *arguments):
    return json.loads(subprocess.check_output(["gh", "api", endpoint, *arguments]))


def validate_run(endpoint, run_id, args):
    run = api(f"{endpoint}/runs/{run_id}")
    require(run["id"] == run_id and run["head_sha"] == args.source_commit
            and run["path"] == WORKFLOW and run["repository"]["full_name"].lower() == args.repository.lower(),
            "Run does not belong to the exact desktop producer")


def artifacts(endpoint, run_id):
    pages = api(f"{endpoint}/runs/{run_id}/artifacts?per_page=100", "--paginate", "--slurp")
    return [artifact for page in pages for artifact in page["artifacts"]]


def candidate_artifacts(endpoint, run_id, source):
    items = artifacts(endpoint, run_id)
    found = {}
    for kind, prefix in ARTIFACT_NAMES.items():
        name = f"{prefix}-{source}"
        candidates = [row for row in items if row["name"] == name and not row["expired"]]
        require(len(candidates) <= 1, f"Duplicate {kind} archives for one producer")
        if candidates:
            found[kind] = candidates[0]
    return found


def download(endpoint, artifact, archive, run_id, sha, size_limit=2 * 1024**3):
    identity = artifact["workflow_run"]
    digest = artifact.get("digest")
    require(artifact["id"] > 0 and 0 < artifact["size_in_bytes"] < size_limit
            and identity["id"] == run_id and identity["head_sha"] == sha
            and isinstance(digest, str) and re.fullmatch("sha256:[a-f0-9]{64}", digest),
            "Artifact does not attest the expected build or digest")
    with archive.open("xb") as output:
        subprocess.run(["gh", "api", f"{endpoint}/artifacts/{artifact['id']}/zip"], check=True, stdout=output)
    with archive.open("rb") as stream:
        observed = hashlib.file_digest(stream, "sha256").hexdigest()
    require(observed == digest.removeprefix("sha256:") and archive.stat().st_size == artifact["size_in_bytes"],
            "Downloaded ZIP failed size or SHA verification")


def summarize(items):
    return {kind: {key: artifact[key] for key in ("id", "name", "digest")} for kind, artifact in items.items()}


def select(args, endpoint):
    run_ids = [args.run_id]
    if args.alternate_run_id is not None:
        require(args.alternate_run_id > 0 and args.alternate_run_id != args.run_id, "Invalid alternate producer")
        run_ids.append(args.alternate_run_id)
    for run_id in run_ids:
        validate_run(endpoint, run_id, args)
    deadline = time.monotonic() + args.wait_seconds
    while True:
        available = []
        for run_id in run_ids:
            chosen = candidate_artifacts(endpoint, run_id, args.source_commit)
            if chosen.keys() == ARTIFACT_NAMES.keys():
                available.append((chosen["windows"].get("created_at", ""), run_id, chosen))
        if available:
            _, selected_run, selected = min(available, key=lambda entry: (entry[0], entry[1]))
            return selected_run, summarize(selected)
        require(time.monotonic() < deadline, "Timed out waiting for one paired, exact Windows producer")
        time.sleep(20)


def read_selection(args, endpoint):
    require(re.fullmatch("[a-f0-9]{40}", args.qa_head_sha) and args.qa_run_id > 0, "Invalid QA selection run identity")
    artifact_name = f"windows11-producer-{args.source_commit}"
    deadline = time.monotonic() + args.wait_seconds
    while True:
        matching = [
            row for row in artifacts(endpoint, args.qa_run_id)
            if row["name"] == artifact_name and not row["expired"]
        ]
        require(len(matching) <= 1, "Expected one shared producer selection for the Windows matrix")
        if matching:
            break
        require(time.monotonic() < deadline, "The QA producer selection is not available")
        time.sleep(20)
    with tempfile.TemporaryDirectory(prefix=".producer-", dir=args.output.parent) as temporary:
        archive = Path(temporary) / "selection.zip"
        download(endpoint, matching[0], archive, args.qa_run_id, args.qa_head_sha, size_limit=65536)
        with zipfile.ZipFile(archive) as records:
            info = records.infolist()
            require(len(info) == 1 and info[0].filename == "selected-producer.json" and info[0].file_size <= 65536,
                    "Unexpected QA selection artifact contents")
            selected = json.loads(records.read(info[0]))
    require(selected["source_commit"] == args.source_commit and selected["repository"] == args.repository
            and selected["workflow"] == WORKFLOW, "The matrix selection does not match this QA run")
    return selected["build_run_id"], selected["artifacts"]


def provenance(args, run_id, assets):
    return {
        "repository": args.repository, "workflow": WORKFLOW, "build_run_id": run_id,
        "source_commit": args.source_commit, "artifacts": assets,
    }


def fetch(args):
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", args.repository), "Invalid repository")
    require(re.fullmatch("[a-f0-9]{40}", args.source_commit) and args.run_id > 0, "Invalid producer identity")
    endpoint = f"repos/{args.repository}/actions"
    if args.qa_run_id is None:
        run_id, selection = select(args, endpoint)
    else:
        run_id, selection = read_selection(args, endpoint)
        require(run_id in (args.run_id, args.alternate_run_id), "The selected producer is outside the allowed pins")
    if args.select_only:
        args.receipt.write_text(json.dumps(provenance(args, run_id, selection), indent=2) + "\n")
        print(f"Selected exact Windows producer {run_id}", flush=True)
        return
    require(args.output is not None, "Archive retrieval requires --output")
    validate_run(endpoint, run_id, args)
    available = candidate_artifacts(endpoint, run_id, args.source_commit)
    require(available.keys() == ARTIFACT_NAMES.keys() and summarize(available) == selection,
            "The selected producer archives changed before staging")
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for kind, expected in (("shared", {"identity.json"}), ("windows", WINDOWS)):
        archive = args.output / f"{kind}.zip"
        download(endpoint, available[kind], archive, run_id, args.source_commit)
        directory = args.output / kind
        directory.mkdir()
        with zipfile.ZipFile(archive) as bundle:
            members = [member for member in bundle.infolist() if not member.is_dir()]
            selected = [member for member in members if member.filename in expected]
            require(len(selected) == len(expected) and {member.filename for member in selected} == expected,
                    f"Required {kind} file names are missing or repeated")
            if kind == "windows":
                require(len(members) == len(selected), "Unexpected Windows artifact files")
            for member in selected:
                limit = 1024**3 if member.filename.endswith(".exe") else 1024**2
                require(0 < member.file_size <= limit, f"Out-of-bounds download size for {member.filename}")
                destination = directory / member.filename
                destination.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(member) as source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output)
        archive.unlink()
    args.receipt.write_text(json.dumps(provenance(args, run_id, selection), indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--alternate-run-id", type=int)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--select-only", action="store_true")
    parser.add_argument("--qa-run-id", type=int)
    parser.add_argument("--qa-head-sha")
    parser.add_argument("--wait-seconds", default=0, type=int)
    fetch(parser.parse_args())


if __name__ == "__main__":
    main()
