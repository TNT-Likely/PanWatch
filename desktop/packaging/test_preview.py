import argparse
import json
from pathlib import Path
import struct

import pytest

from desktop.packaging import preview


SOURCE = "a" * 40


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def pe_header(*, signed=False, pe32_plus=True):
    image = bytearray(512)
    image[:2] = b"MZ"
    offset = 64
    struct.pack_into("<I", image, 60, offset)
    image[offset:offset + 4] = b"PE\0\0"
    struct.pack_into("<H", image, offset + 20, 240)
    optional = offset + 24
    struct.pack_into("<H", image, optional, 0x20B if pe32_plus else 0x10B)
    directories = optional + (108 if pe32_plus else 92)
    struct.pack_into("<I", image, directories, 16)
    if signed:
        struct.pack_into("<II", image, directories + 36, 448, 16)
    return image


@pytest.fixture
def inputs(tmp_path):
    shared = {
        "version": "0.1.0",
        "source_commit": SOURCE,
        "frontend_sha256": "b" * 64,
        "capability_contract_sha256": preview.digest(preview.CONTRACT),
        "server_compatibility_version": "0.27.0",
    }
    manifest = tmp_path / "identity.json"
    write_json(manifest, shared)
    for platform, arch, minimum, filename in (
        ("windows", "x86_64", "11", preview.WINDOWS),
        ("macos", "arm64", "14.0", preview.MACOS),
    ):
        directory = tmp_path / platform
        directory.mkdir()
        installer = directory / filename
        windows = platform == "windows"
        installer.write_bytes(pe_header() if windows else b"synthetic DMG fixture")
        checksum = preview.digest(installer)
        write_json(directory / f"{platform}-candidate.json", {
            **shared, "candidate": f"{platform}-desktop", "os": platform, "arch": arch,
            "minimum_system": minimum, "signed": not windows, "assets": {filename: checksum},
        })
        signing = {"authenticode": "NotSigned"} if windows else {"gatekeeper": "Notarized Developer ID", "stapler": "PASS"}
        write_json(tmp_path / f"{platform}-acceptance.json", {
            "source_commit": SOURCE, "version": "0.1.0", "installer_sha256": checksum, "os": platform,
            "arch": arch, "checks": {check: "PASS" for check in preview.REQUIRED_CHECKS}, **signing,
        })
    for component in ("app", "dmg"):
        write_json(tmp_path / "macos" / f"{component}-notarization.json", {"id": f"test-{component}", "status": "Accepted"})
    return argparse.Namespace(
        source_commit=SOURCE, shared_manifest=manifest, windows=tmp_path / "windows", macos=tmp_path / "macos",
        windows_acceptance=tmp_path / "windows-acceptance.json", macos_acceptance=tmp_path / "macos-acceptance.json",
        out=tmp_path / "payload", notes=tmp_path / "notes.md",
    )


def draft_snapshot(directory, *, published=False, version=preview.VERSION):
    return {
        "id": 1,
        "tag_name": f"desktop/{version}",
        "prerelease": True,
        "draft": not published,
        "assets": [
            {
                "name": path.name, "state": "uploaded", "content_type": "application/octet-stream",
                "size": path.stat().st_size, "digest": "sha256:" + preview.digest(path),
            }
            for path in directory.iterdir()
        ],
    }


def verify_inputs(payload, snapshot, *, published=False, tag_commit=SOURCE, version=preview.VERSION):
    release_json = payload.parent / "release.json"
    write_json(release_json, snapshot)
    return argparse.Namespace(
        source_commit=SOURCE, tag_commit=tag_commit, payload=payload, version=version,
        release_json=release_json, release_id=1, published=published,
    )


def test_assembles_unsigned_windows_and_notarized_macos_manual_preview(inputs):
    manifest = preview.assemble(inputs)
    assert manifest["version"] == "0.1.0"
    assert manifest["tag"] == "desktop/0.1.0"
    assert manifest["install_mode"] == "manual_download"
    assert manifest["assets"][preview.WINDOWS]["signing"] == "unsigned"
    assert manifest["assets"][preview.MACOS]["signing"] == "notarized"
    assert {path.name for path in inputs.out.iterdir()} == set(preview.CONTENT_TYPES)
    assert "Windows security policy may block installation" in inputs.notes.read_text()
    for published in (False, True):
        verified = preview.verify(
            verify_inputs(inputs.out, draft_snapshot(inputs.out, published=published), published=published)
        )
        assert verified["assets_verified"] == 4
        assert verified["draft"] is not published


@pytest.mark.parametrize(("file_name", "update", "message"), [
    ("windows/windows-candidate.json", {"version": "0.27.1-rc.9"}, "does not match"),
    ("windows/windows-candidate.json", {"server_compatibility_version": "0.1.0"}, "does not match"),
    ("windows/windows-candidate.json", {"signed": None}, "signing status"),
    ("macos/macos-candidate.json", {"signed": False}, "signing status"),
    ("macos/dmg-notarization.json", {"status": "Invalid"}, "did not accept"),
    ("windows-acceptance.json", {"installer_sha256": "c" * 64}, "different installer"),
    ("windows-acceptance.json", {"authenticode": "Valid"}, "NotSigned"),
    ("macos-acceptance.json", {"gatekeeper": "Apple Development"}, "Gatekeeper"),
    ("macos-acceptance.json", {"checks": {"installed": "PASS", "local_workspace": "PASS"}}, "incomplete"),
])
def test_rejects_mismatched_build_and_unverified_installation(inputs, file_name, update, message):
    path = inputs.out.parent / file_name
    write_json(path, {**json.loads(path.read_bytes()), **update})
    with pytest.raises(ValueError, match=message):
        preview.assemble(inputs)
    assert not inputs.out.exists()


def test_rejects_non_preview_release_or_wrong_peeled_tag(inputs):
    preview.assemble(inputs)
    snapshot = draft_snapshot(inputs.out)
    with pytest.raises(ValueError, match="source commit"):
        preview.verify(verify_inputs(inputs.out, snapshot, tag_commit="c" * 40))
    with pytest.raises(ValueError, match="preview state"):
        preview.verify(verify_inputs(inputs.out, {**snapshot, "prerelease": False}))
    with pytest.raises(ValueError, match="GitHub tag"):
        preview.verify(verify_inputs(inputs.out, {**snapshot, "tag_name": "desktop-0.1.0"}))


def test_rejects_uploaded_asset_mismatch_and_missing_platform(inputs):
    preview.assemble(inputs)
    snapshot = draft_snapshot(inputs.out)
    snapshot["assets"][0]["digest"] = "sha256:" + "d" * 64
    with pytest.raises(ValueError, match="does not match"):
        preview.verify(verify_inputs(inputs.out, snapshot))
    snapshot = draft_snapshot(inputs.out)
    snapshot["assets"] = [asset for asset in snapshot["assets"] if asset["name"] != preview.WINDOWS]
    with pytest.raises(ValueError, match="missing a preview asset"):
        preview.verify(verify_inputs(inputs.out, snapshot))


@pytest.mark.parametrize("pe32_plus", [False, True])
def test_detects_actual_pe_certificate_entry(tmp_path: Path, pe32_plus):
    installer = tmp_path / preview.WINDOWS
    installer.write_bytes(pe_header(pe32_plus=pe32_plus))
    preview.require_unsigned_pe(installer)
    installer.write_bytes(pe_header(signed=True, pe32_plus=pe32_plus))
    with pytest.raises(ValueError, match="embedded signature"):
        preview.require_unsigned_pe(installer)


@pytest.fixture
def edition_inputs(tmp_path):
    shared = {
        "version": "0.2.0",
        "source_commit": SOURCE,
        "frontend_sha256": "b" * 64,
        "capability_contract_sha256": preview.digest(preview.CONTRACT),
        "server_compatibility_version": "0.27.0",
    }
    manifest = tmp_path / "identity.json"
    write_json(manifest, shared)
    candidates = tmp_path / "candidates"
    candidates.mkdir()
    for platform, arch, minimum, suffix in (
        ("macos", "arm64", "14.0", "macOS-arm64.dmg"),
        ("windows", "x86_64", "11", "Windows-x64-setup.exe"),
    ):
        windows = platform == "windows"
        for edition in ("lite", "full"):
            directory = candidates / f"{platform}-{edition}"
            directory.mkdir()
            installer = directory / f"PanWatch-{edition.title()}-{suffix}"
            installer.write_bytes((pe_header() if windows else b"synthetic DMG fixture") + edition.encode())
            checksum = preview.digest(installer)
            write_json(directory / f"{platform}-candidate.json", {
                **shared, "candidate": f"{platform}-desktop", "os": platform, "arch": arch,
                "minimum_system": minimum, "signed": not windows, "edition": edition,
                "assets": {installer.name: checksum},
            })
            signing = {"authenticode": "NotSigned"}
            if not windows:
                signing = {"gatekeeper": "Notarized Developer ID", "stapler": "PASS"}
                for part in ("app", "dmg"):
                    write_json(directory / f"{part}-notarization.json",
                               {"id": f"test-{platform}-{edition}-{part}", "status": "Accepted"})
            checks = {"installed": "PASS", "remote_workspace": "PASS", "edition_switch": "PASS"}
            if windows:
                checks.update(webview_runtime_present="PASS", webview_runtime_missing="PASS")
            if edition == "lite":
                checks["no_local_backend"] = "PASS"
            else:
                checks.update(local_workspace="PASS", offline_install="PASS",
                              chart_first_use="PASS", chart_cached_offline="PASS")
            write_json(directory / "installed-acceptance.json", {
                **shared, **signing, "os": platform, "arch": arch, "edition": edition,
                "installer_sha256": checksum, "checks": checks,
            })
    return argparse.Namespace(
        source_commit=SOURCE, version="0.2.0", shared_manifest=manifest, candidates=candidates,
        out=tmp_path / "payload", notes=tmp_path / "notes.md",
    )


def test_assembles_and_verifies_one_release_with_all_four_installers(edition_inputs):
    manifest = preview.assemble(edition_inputs)
    assert manifest["schema"] == 2
    assert manifest["tag"] == "desktop/0.2.0"
    assert manifest["assets"].keys() == {
        "PanWatch-Lite-macOS-arm64.dmg", "PanWatch-Full-macOS-arm64.dmg",
        "PanWatch-Lite-Windows-x64-setup.exe", "PanWatch-Full-Windows-x64-setup.exe",
    }
    for name, asset in manifest["assets"].items():
        assert asset["edition"] == name.split("-")[1].lower()
        assert asset["size_bytes"] == (edition_inputs.out / name).stat().st_size
    assert "**Lite**" in edition_inputs.notes.read_text()
    assert "**Full**" in edition_inputs.notes.read_text()
    for published in (False, True):
        verification = verify_inputs(
            edition_inputs.out,
            draft_snapshot(edition_inputs.out, version=edition_inputs.version, published=published),
            published=published,
            version=edition_inputs.version,
        )
        verification.shared_manifest = edition_inputs.shared_manifest
        assert preview.verify(verification)["assets_verified"] == 6


@pytest.mark.parametrize(("receipt", "change", "message"), [
    ("windows-lite/windows-candidate.json", {"edition": "full"}, "expected edition"),
    ("windows-lite/windows-candidate.json", {"frontend_sha256": "c" * 64}, "identity does not match"),
    ("macos-full/installed-acceptance.json", {"edition": "lite"}, "expected edition"),
    ("macos-full/installed-acceptance.json", {"frontend_sha256": "c" * 64}, "shared desktop identity"),
    ("macos-full/installed-acceptance.json", {"installer_sha256": "c" * 64}, "different installer"),
    ("macos-full/installed-acceptance.json", {"stapler": "FAIL"}, "Gatekeeper"),
    ("macos-lite/dmg-notarization.json", {"status": "Invalid"}, "did not accept"),
])
def test_edition_receipts_bind_identity_bytes_and_native_signing(edition_inputs, receipt, change, message):
    path = edition_inputs.candidates / receipt
    write_json(path, {**json.loads(path.read_bytes()), **change})
    with pytest.raises(ValueError, match=message):
        preview.assemble(edition_inputs)
    assert not edition_inputs.out.exists()


@pytest.mark.parametrize(("edition", "check", "value", "message"), [
    ("macos-lite", "no_local_backend", "FAIL", "incomplete"),
    ("macos-lite", "local_workspace", "PASS", "unexpected local workspace"),
    ("windows-lite", "webview_runtime_missing", "NOT_RUN", "incomplete"),
    ("windows-full", "webview_runtime_missing", "NOT_RUN", "incomplete"),
    ("windows-full", "chart_first_use", "FAIL", "incomplete"),
    ("macos-full", "chart_cached_offline", "NOT_RUN", "incomplete"),
    ("windows-full", "offline_install", "FAIL", "incomplete"),
    ("windows-full", "local_workspace", "FAIL", "incomplete"),
    ("macos-full", "edition_switch", "NOT_RUN", "incomplete"),
])
def test_requires_installed_acceptance_for_each_edition(edition_inputs, edition, check, value, message):
    path = edition_inputs.candidates / edition / "installed-acceptance.json"
    receipt = json.loads(path.read_bytes())
    receipt["checks"][check] = value
    write_json(path, receipt)
    with pytest.raises(ValueError, match=message):
        preview.assemble(edition_inputs)


def test_rejects_oversized_lite_and_partial_candidate_matrix(edition_inputs):
    installer = edition_inputs.candidates / "windows-lite" / "PanWatch-Lite-Windows-x64-setup.exe"
    with installer.open("r+b") as file:
        file.truncate(preview.LITE_MAX_BYTES + 1)
    with pytest.raises(ValueError, match="5 MiB"):
        preview.assemble(edition_inputs)
    folder = edition_inputs.candidates / "windows-lite"
    folder.rename(edition_inputs.candidates / "surprise")
    with pytest.raises(ValueError, match="each platform and edition"):
        preview.assemble(edition_inputs)


@pytest.mark.parametrize("installer", preview.EDITION_INSTALLERS)
def test_edition_budget_is_inclusive_and_platform_specific(installer):
    limit = (5 if installer.edition == "lite" else 130 if installer.os == "macos" else 100) * 1024**2
    preview.require_installer_size(installer, limit)
    with pytest.raises(ValueError, match="installer budget"):
        preview.require_installer_size(installer, limit + 1)


def test_rejects_release_readback_with_missing_or_duplicated_edition(edition_inputs):
    preview.assemble(edition_inputs)
    payload, version = edition_inputs.out, edition_inputs.version
    snapshot = draft_snapshot(payload, version=version)
    snapshot["assets"].pop()
    with pytest.raises(ValueError, match="missing a preview asset"):
        preview.verify(verify_inputs(payload, snapshot, version=version))
    snapshot = draft_snapshot(payload, version=version)
    snapshot["assets"].append(snapshot["assets"][0])
    with pytest.raises(ValueError, match="duplicate"):
        preview.verify(verify_inputs(payload, snapshot, version=version))


@pytest.fixture
def stable_inputs(edition_inputs):
    args = edition_inputs
    args.version, args.channel = "0.3.0", "stable"
    for path in [args.shared_manifest, *args.candidates.glob("*/*-candidate.json"),
                 *args.candidates.glob("*/installed-acceptance.json")]:
        record = {**preview.read_object(path), "version": args.version}
        if path.name == "installed-acceptance.json" and record["os"] == "windows":
            record["checks"].update(windows_11_chained_upgrade="PASS", previous_version_migration="PASS")
            record["windows_11_upgrade"] = {
                "versions": ["0.1.0", "0.2.0", "0.2.1", args.version],
                "migration_versions": ["0.2.2", args.version],
                "extra_files": 0, "workspace_preserved": True,
            }
        write_json(path, record)
    return args


def test_stable_channel_cli_preserves_manual_distribution_and_docker_latest(stable_inputs, monkeypatch, capsys):
    args = stable_inputs
    common = ["--channel", "stable", "--version", args.version, "--source-commit", SOURCE,
              "--shared-manifest", str(args.shared_manifest)]
    monkeypatch.setattr("sys.argv", ["preview.py", "assemble", *common, "--out", str(args.out),
                                     "--notes", str(args.notes), "--candidates", str(args.candidates)])
    preview.main()
    manifest = json.loads(capsys.readouterr().out)
    assert manifest == preview.read_object(args.out / preview.MANIFEST)
    assert manifest["channel"] == "stable"
    assert manifest["install_mode"] == "manual_download"
    assert manifest["tag"] == "desktop/0.3.0"
    for target in preview.EDITION_INSTALLERS:
        signing = "unsigned" if target.os == "windows" else "notarized"
        assert manifest["assets"][target.filename]["signing"] == signing
    notes = args.notes.read_text()
    assert "preview" not in notes.lower()
    assert "unsigned installers" in notes and "notarized" in notes and "manually" in notes
    for published in (False, True):
        snapshot = draft_snapshot(args.out, published=published, version=args.version)
        snapshot["prerelease"] = False
        path = args.out.parent / "github.json"
        write_json(path, snapshot)
        cli = ["preview.py", "verify", *common, "--release-json", str(path), "--payload", str(args.out),
               "--release-id", "1", "--tag-commit", SOURCE]
        if published:
            cli.extend(["--published", "--docker-latest-before", "0.27.0", "--docker-latest-after", "0.27.0"])
        monkeypatch.setattr("sys.argv", cli)
        preview.main()
        result = json.loads(capsys.readouterr().out)
        assert not result["prerelease"] and result["draft"] is not published
        assert result["assets_verified"] == 6


@pytest.mark.parametrize("version", ["0.1.0", "0.3.0-rc.1", "0.3.0-beta.1"])
def test_stable_rejects_nonfinal_or_legacy_versions(version):
    args = argparse.Namespace(channel="stable", version=version)
    for command in (preview.assemble, preview.verify):
        with pytest.raises(ValueError, match="version"):
            command(args)


@pytest.mark.parametrize(("edition", "field", "value"), [
    ("lite", "windows_11_chained_upgrade", "NOT_RUN"),
    ("full", "previous_version_migration", "FAIL"),
    ("full", "workspace_preserved", False),
    ("lite", "extra_files", 1),
    ("full", "extra_files", False),
    ("lite", "extra_bytes", 1),
    ("lite", "versions", ["0.2.2", "0.3.0"]),
    ("full", "versions", ["0.1.0", "0.2.0", "0.2.1"]),
    ("lite", "versions", ["0.1.0", "0.2.2", "0.2.1", "0.3.0"]),
    ("lite", "migration_versions", ["0.3.0", "0.3.0"]),
    ("full", "migration_versions", []),
])
def test_stable_requires_windows_11_chain_and_separate_migration(stable_inputs, edition, field, value):
    path = stable_inputs.candidates / f"windows-{edition}" / "installed-acceptance.json"
    receipt = preview.read_object(path)
    section = "checks" if field in receipt["checks"] else "windows_11_upgrade"
    receipt[section][field] = value
    write_json(path, receipt)
    with pytest.raises(ValueError, match="incomplete|Windows 11"):
        preview.assemble(stable_inputs)
    assert not stable_inputs.out.exists()


@pytest.mark.parametrize(("change", "before", "after", "message"), [
    ({"prerelease": True}, "0.27.0", "0.27.0", "stable state"),
    ({"make_latest": "true"}, "0.27.0", "0.27.0", "latest"),
    ({"make_latest": True}, "0.27.0", "0.27.0", "latest"),
    ({}, None, None, "latest"),
    ({}, "0.27.0", "desktop/0.3.0", "latest"),
    ({}, "desktop/0.3.0", "desktop/0.3.0", "latest"),
    ({}, "0.27.0", "0.27.1", "latest"),
])
def test_stable_readback_guards_latest(stable_inputs, change, before, after, message):
    preview.assemble(stable_inputs)
    snapshot = draft_snapshot(stable_inputs.out, published=True, version=stable_inputs.version)
    snapshot.update({"prerelease": False, **change})
    args = verify_inputs(stable_inputs.out, snapshot, published=True, version=stable_inputs.version)
    args.channel = "stable"
    args.docker_latest_before, args.docker_latest_after = before, after
    with pytest.raises(ValueError, match=message):
        preview.verify(args)


def test_cannot_relabel_a_preview_manifest_by_changing_github_state(edition_inputs):
    preview.assemble(edition_inputs)
    snapshot = draft_snapshot(edition_inputs.out, version=edition_inputs.version)
    snapshot["prerelease"] = False
    args = verify_inputs(edition_inputs.out, snapshot, version=edition_inputs.version)
    args.channel = "stable"
    with pytest.raises(ValueError, match="channel"):
        preview.verify(args)
