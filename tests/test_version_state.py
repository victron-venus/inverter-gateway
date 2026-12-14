"""Tests for the single-source version state gate."""

from __future__ import annotations

import json
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import version_state  # noqa: E402


def repo(tmp_path: Path, version: str = "0.2.23", files: dict[str, str] | None = None) -> Path:
    declarations = files or {"pyproject.toml": f'version = "{version}"'}
    (tmp_path / "VERSION").write_text(f"{version}\n")
    (tmp_path / ".release-policy.json").write_text(
        json.dumps(
            {
                "versioning": {
                    "files": [{"path": name, "format": "toml", "value": "package"} for name in declarations]
                }
            }
        )
    )
    for name in declarations:
        path = tmp_path / name
        if not path.exists():
            path.write_text(declarations[name])
    return tmp_path


def wheel(path: Path, version: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"pkg-{version}.dist-info/METADATA", f"Name: pkg\nVersion: {version}\n")
    return path


def sdist(path: Path, version: str) -> Path:
    payload = f"Name: pkg\nVersion: {version}\n".encode()
    info = tarfile.TarInfo("pkg/PKG-INFO")
    info.size = len(payload)
    with tarfile.open(path, "w:gz") as archive:
        archive.addfile(info, __import__("io").BytesIO(payload))
    return path


def oci(path: Path, label: str) -> Path:
    config = json.dumps({"config": {"Labels": {version_state.OCI_LABEL: label}}}).encode()
    info = tarfile.TarInfo("blobs/sha256/abc")
    info.size = len(config)
    with tarfile.open(path, "w") as archive:
        archive.addfile(info, __import__("io").BytesIO(config))
    return path


def test_bump_touches_only_the_authored_file(tmp_path):
    root = repo(tmp_path)
    result = version_state.bump(root, "0.3.0")
    assert result == {"previous": "0.2.23", "version": "0.3.0", "files_changed": ["VERSION"]}
    assert (root / "VERSION").read_text() == "0.3.0\n"


@pytest.mark.parametrize("value", ["0.3", "v0.3.0", "0.3.0+state", "zero"])
def test_bump_rejects_anything_that_is_not_a_release(tmp_path, value):
    root = repo(tmp_path)
    with pytest.raises(version_state.VersionStateError):
        version_state.bump(root, value)


def test_check_reports_every_placeholder(tmp_path):
    root = repo(tmp_path, files={"pyproject.toml": 'version = "0.0.0+state"'})
    assert version_state.check(root)["placeholders"] == {"pyproject.toml": 1}


def test_check_rejects_a_publishable_tree(tmp_path):
    root = repo(tmp_path)
    with pytest.raises(version_state.VersionStateError, match="does not carry 0.0.0\\+state"):
        version_state.check(root)


def test_check_rejects_a_bad_authored_version(tmp_path):
    root = repo(tmp_path, files={"pyproject.toml": 'version = "0.0.0+state"'})
    (root / "VERSION").write_text("0.0.0+state\n")
    with pytest.raises(version_state.VersionStateError, match="not X.Y.Z"):
        version_state.check(root)


def test_stamp_writes_the_authored_number_and_is_idempotent(tmp_path):
    root = repo(tmp_path, files={"pyproject.toml": 'version = "0.0.0+state"'})
    assert version_state.stamp(root, "0.2.23")["stamped"] == {"pyproject.toml": 1}
    assert version_state.stamp(root, "0.2.23")["stamped"] == {"pyproject.toml": 0}
    assert 'version = "0.2.23"' in (root / "pyproject.toml").read_text()


def test_stamp_rejects_a_placeholder_target(tmp_path):
    root = repo(tmp_path, files={"pyproject.toml": 'version = "0.0.0+state"'})
    with pytest.raises(version_state.VersionStateError):
        version_state.stamp(root, "0.0.0+state")


def test_semver_and_numeric_placeholders_follow_the_file_format(tmp_path):
    assert version_state.placeholder("package.json", {"format": "json"}) == "0.0.0-state"
    assert version_state.placeholder("Cargo.toml", {"format": "toml"}) == "0.0.0-state"
    assert version_state.placeholder("project.pbxproj", {"format": "pbxproj"}) == "0.0.0"
    assert version_state.placeholder("pyproject.toml", {"format": "toml"}) == "0.0.0+state"


def test_guard_accepts_a_release_and_rejects_the_placeholder(tmp_path):
    good = wheel(tmp_path / "pkg-0.2.23-py3-none-any.whl", "0.2.23")
    bad = wheel(tmp_path / "pkg-0.0.0+state-py3-none-any.whl", "0.0.0+state")
    assert version_state.guard([good], "0.2.23")[0]["version"] == "0.2.23"
    with pytest.raises(version_state.VersionStateError, match="placeholder"):
        version_state.guard([bad], None)


def test_guard_reads_an_sdist(tmp_path):
    artifact = sdist(tmp_path / "pkg-0.2.23.tar.gz", "0.2.23")
    assert version_state.guard([artifact], None)[0]["version"] == "0.2.23"


def test_guard_rejects_a_mismatched_expectation(tmp_path):
    artifact = wheel(tmp_path / "pkg-0.2.23-py3-none-any.whl", "0.2.23")
    with pytest.raises(version_state.VersionStateError, match="expected"):
        version_state.guard([artifact], "0.2.24")


def test_guard_reads_the_oci_label(tmp_path):
    artifact = oci(tmp_path / "candidate.oci.tar", "0.2.23")
    assert version_state.guard([artifact], "0.2.23")[0]["version"] == "0.2.23"
    sentinel = oci(tmp_path / "sentinel.oci.tar", "0.0.0+state")
    with pytest.raises(version_state.VersionStateError, match="placeholder"):
        version_state.guard([sentinel], None)


def test_guard_rejects_an_archive_without_the_label(tmp_path):
    artifact = sdist(tmp_path / "pkg-0.2.23.oci.tar", "0.2.23")
    with pytest.raises(version_state.VersionStateError, match="no org.opencontainers"):
        version_state.guard([artifact], None)


def test_guard_rejects_an_empty_selection(tmp_path):
    with pytest.raises(version_state.VersionStateError, match="No artifacts"):
        version_state.guard([], None)


def test_main_returns_one_on_a_refused_state(tmp_path, capsys):
    root = repo(tmp_path)
    assert version_state.main(["check", "--root", str(root)]) == 1
    assert "does not carry" in capsys.readouterr().err


def test_main_prints_json_on_success(tmp_path, capsys):
    root = repo(tmp_path, files={"pyproject.toml": 'version = "0.0.0+state"'})
    assert version_state.main(["check", "--root", str(root)]) == 0
    assert json.loads(capsys.readouterr().out)["authored"] == "0.2.23"
