import base64
import hashlib
import io
import sys
import tarfile

import pytest

import release


SOURCE = "d" * 40


@pytest.fixture
def candidate(tmp_path):
    version = "0.27.1"
    public_key = tmp_path / "updater.pub"
    public_key.write_bytes(base64.b64encode(b"test key used only to verify the release gate's inputs"))
    (tmp_path / release.DMG).write_bytes(b"disk image")
    with tarfile.open(tmp_path / release.UPDATE, "w:gz") as archive:
        entry = tarfile.TarInfo("PanWatch.app/Contents/Info.plist")
        entry.size = 5
        archive.addfile(entry, io.BytesIO(b"plist"))
    (tmp_path / release.SIGNATURE).write_bytes(base64.b64encode(b"trusted comment: timestamp:0\tversion:0.27.1\n"))
    manifest = {
        "version": version, "source_commit": SOURCE, "os": "macos", "arch": "arm64", "minimum_system": "14.0",
        "signed": True, "updater_public_key_sha256": hashlib.sha256(public_key.read_bytes()).hexdigest(),
        "capability_contract_sha256": release.digest(release.CONTRACT),
        "assets": {name: release.digest(tmp_path / name) for name in (release.DMG, release.UPDATE, release.SIGNATURE)},
    }
    release.write_json(tmp_path / "macos-candidate.json", manifest)
    for receipt in ("app-notarization.json", "dmg-notarization.json"):
        release.write_json(tmp_path / receipt, {"status": "Accepted"})
    evidence = tmp_path / "acceptance.json"
    release.write_json(evidence, {"source_commit": SOURCE, "assets": manifest["assets"],
                                   "systems": {key: dict.fromkeys(release.CHECKS, "PASS") for key in ("14.0", "27.0")}})
    return tmp_path, evidence, public_key, version


def test_release_requires_exact_signed_sizes_and_sources(candidate, monkeypatch):
    commands = []
    monkeypatch.setattr(release, "run", lambda *items: commands.append(items))
    release.verify_release(*candidate, SOURCE)
    directory, *_ = candidate
    manifest = release.read_json(directory / "macos-update.json")
    assert manifest["platforms"]["darwin-aarch64"]["url"].endswith("/0.27.1/PanWatch-macOS-arm64.app.tar.gz")
    assert commands[0][:3] == ("/usr/bin/xcrun", "stapler", "validate")
    assert commands[1][:2] == ("minisign", "-Vm")
    (directory / release.UPDATE).write_bytes(b"changed after signing")
    with pytest.raises(ValueError, match="artifact is missing or changed"):
        release.verify_release(*candidate, SOURCE)


def test_release_rejects_unsigned_and_incomplete_evidence(candidate):
    directory, evidence, *_ = candidate
    manifest = release.read_json(directory / "macos-candidate.json")
    release.write_json(directory / "macos-candidate.json", {**manifest, "signed": False})
    with pytest.raises(ValueError, match="does not match the release identity"):
        release.verify_release(*candidate, SOURCE)
    release.write_json(directory / "macos-candidate.json", manifest)
    cases = release.read_json(evidence)
    cases["systems"]["14.0"]["D14"] = "NOT_RUN"
    release.write_json(evidence, cases)
    with pytest.raises(ValueError, match="incomplete on macOS 14.0"):
        release.verify_release(*candidate, SOURCE)
    assert not (directory / "macos-update.json").exists()


@pytest.mark.parametrize("flag", ["--manual-download", "--manual-preview"])
def test_manual_distribution_requires_notarization(monkeypatch, tmp_path, capsys, flag):
    monkeypatch.setattr(release.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(release.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(sys, "argv", [
        "release.py", "package", "--app", str(tmp_path / "PanWatch.app"), "--output", str(tmp_path),
        "--version", "0.3.0", "--source-commit", SOURCE, "--edition", "lite", flag,
    ])
    with pytest.raises(SystemExit) as exc:
        release.main()
    assert exc.value.code == 1
    assert "require Developer ID notarization" in capsys.readouterr().err
