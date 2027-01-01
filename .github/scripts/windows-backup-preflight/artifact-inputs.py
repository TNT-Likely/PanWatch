#!/usr/bin/env python3
"""Bind both downloadable inputs to one exact PanWatch desktop build run."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path


FILES = {
    "windows": {"PanWatch-Windows-x64-setup.exe", "windows-candidate.json"},
    "shared": {"identity.json"},
}
WORKFLOW = ".github/workflows/desktop-macos.yml"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def api(endpoint, *arguments):
    return json.loads(subprocess.check_output(["gh", "api", endpoint, *arguments]))


def retrieve(artifact, endpoint, output, kind):
    digest = artifact["digest"]
    require(re.fullmatch("sha256:[0-9a-f]{64}", digest), "Artifact must have a GitHub SHA-256 digest")
    archive = output / f"{kind}.zip"
    with archive.open("xb") as stream:
        subprocess.run(["gh", "api", f"{endpoint}/artifacts/{artifact['id']}/zip"], stdout=stream, check=True)
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(actual == digest.removeprefix("sha256:"), f"Downloaded {kind} artifact digest differs from GitHub metadata")

    directory = output / kind
    directory.mkdir()
    with zipfile.ZipFile(archive) as bundle:
        members = [member for member in bundle.infolist() if member.filename in FILES[kind]]
        require(len(members) == len(FILES[kind]) and {member.filename for member in members} == FILES[kind],
                f"Unexpected {kind} file names in build artifact")
        for member in members:
            limit = 1024**3 if member.filename.endswith(".exe") else 1024**2
            require(0 < member.file_size <= limit, f"Out-of-bounds download size for {member.filename}")
            with bundle.open(member) as source, (directory / member.filename).open("xb") as destination:
                shutil.copyfileobj(source, destination)
    archive.unlink()


def stage(args):
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", args.repository), "Invalid repository")
    require(re.fullmatch("[a-f0-9]{40}", args.source_commit), "Expected the full production commit SHA")
    require(args.run_id > 0, "Invalid GitHub Actions run ID")
    endpoint = f"repos/{args.repository}/actions"
    run = api(f"{endpoint}/runs/{args.run_id}")
    require(run["id"] == args.run_id and run["head_sha"] == args.source_commit and run["path"] == WORKFLOW,
            "The requested workflow run does not identify the expected desktop build")
    require(run["status"] == "completed" and run["conclusion"] == "success", "Expected a completed successful paired RC build")
    require(run["repository"]["full_name"].lower() == args.repository.lower(), "Build belongs to a different repository")

    pages = api(f"{endpoint}/runs/{args.run_id}/artifacts?per_page=100", "--paginate", "--slurp")
    artifacts = [artifact for page in pages for artifact in page["artifacts"]]
    names = {
        "windows": f"windows-x64-candidate-{args.source_commit}",
        "shared": f"desktop-frontend-{args.source_commit}",
    }
    selected = {}
    for kind, name in names.items():
        matches = [artifact for artifact in artifacts if artifact["name"] == name and not artifact["expired"]]
        require(len(matches) == 1, f"Expected one live {name} artifact in build {args.run_id}")
        artifact = matches[0]
        identity = artifact["workflow_run"]
        require(artifact["id"] > 0 and artifact["size_in_bytes"] > 0
                and identity["id"] == args.run_id and identity["head_sha"] == args.source_commit,
                f"Mismatching workflow identity for {name}")
        selected[kind] = artifact

    require(selected["windows"]["id"] == args.windows_artifact_id, "Unexpected Windows artifact ID")
    args.output.mkdir(mode=0o700)
    for kind, artifact in selected.items():
        retrieve(artifact, endpoint, args.output, kind)
    metadata = json.loads((args.output / "windows/windows-candidate.json").read_text(encoding="utf-8-sig"))
    for key in ("launcher_sha256", "backend_sha256"):
        require(re.fullmatch("[a-f0-9]{64}", metadata.get(key, "")), f"Definitive Windows build lacks {key}")

    value = {
        "repository": args.repository,
        "workflow": WORKFLOW,
        "build_run_id": args.run_id,
        "source_commit": args.source_commit,
        "artifacts": {
            kind: {key: artifact[key] for key in ("id", "name", "digest")}
            for kind, artifact in selected.items()
        },
    }
    args.receipt.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--windows-artifact-id", required=True, type=int)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    stage(parser.parse_args())


if __name__ == "__main__":
    main()
