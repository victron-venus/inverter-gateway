#!/usr/bin/env python3
"""Single-source release versions: one committed number, placeholders elsewhere.

The tree carries exactly one authored release number in ``VERSION``. Every
packaging or manifest field declared by ``.release-policy.json`` ->
``versioning.files`` carries the placeholder ``0.0.0+state`` instead of a
release, so a checkout cannot be published or tagged by accident. A build stamps
the authored version over the placeholder before packaging, and ``guard`` proves
the artifact that leaves the build carries the authored number.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path

PEP440_PLACEHOLDER = "0.0.0+state"
SEMVER_PLACEHOLDER = "0.0.0-state"
NUMERIC_PLACEHOLDER = "0.0.0"
VERSION_FILE = "VERSION"
POLICY = ".release-policy.json"
RELEASE = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\Z", re.ASCII)
PLACEHOLDER = re.compile(r"(?:\+state\Z|\.dev\d*\Z|-state(?:\.\d+)?\Z|\+local\Z|^0\.0\.0\Z)", re.ASCII)
OCI_LABEL = "org.opencontainers.image.version"


class VersionStateError(ValueError):
    """Raised for every refused state, with an operator-readable reason."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise VersionStateError(message)


def declared_paths(root: Path) -> list[tuple[str, str]]:
    """Return each owned version file with the placeholder its format requires."""
    policy = json.loads((root / POLICY).read_text())
    versioning = policy.get("versioning")
    require(isinstance(versioning, dict), f"{POLICY} declares no versioning block")
    seen: dict[str, str] = {}
    for item in versioning.get("files", []):
        name = item.get("path")
        require(isinstance(name, str), f"Bad declared path: {name}")
        seen.setdefault(name, placeholder(name, item))
    require(seen, "No version-carrying files are declared")
    return list(seen.items())


def placeholder(name: str, item: dict[str, object]) -> str:
    """Pick the placeholder that the file's own ecosystem cannot publish."""
    if item.get("format") == "pbxproj" or item.get("value") in {"build", "apple-build"}:
        return NUMERIC_PLACEHOLDER
    if item.get("format") in {"json", "npm-lock", "cargo-lock"}:
        return SEMVER_PLACEHOLDER
    if name.endswith("Cargo.toml"):
        return SEMVER_PLACEHOLDER
    return PEP440_PLACEHOLDER


def read_authored(root: Path) -> str:
    """Read and validate the one committed release number."""
    path = root / VERSION_FILE
    require(path.is_file(), f"Missing {VERSION_FILE}")
    text = path.read_text().strip()
    require(RELEASE.match(text) is not None, f"{VERSION_FILE} is not X.Y.Z: {text!r}")
    return text


def check_release(value: str) -> str:
    """Reject any value that is not a three-part release number."""
    require(RELEASE.match(value) is not None, f"Not a release version: {value!r}")
    return value


def check(root: Path) -> dict[str, object]:
    """Prove the tree is in single-source state: one number, placeholders elsewhere."""
    authored = read_authored(root)
    report = {"authored": authored, "version_file": VERSION_FILE, "placeholders": {}}
    for name, sentinel in declared_paths(root):
        path = root / name
        require(path.is_file(), f"Declared version file is missing: {name}")
        text = path.read_text(errors="replace")
        count = text.count(sentinel)
        require(count > 0, f"Declared version file does not carry {sentinel}: {name}")
        report["placeholders"][name] = count
    return report


def stamp(root: Path, version: str) -> dict[str, object]:
    """Write the authored version over every declared placeholder."""
    check_release(version)
    report: dict[str, object] = {"version": version, "stamped": {}}
    for name, sentinel in declared_paths(root):
        path = root / name
        text = path.read_text(errors="replace")
        count = text.count(sentinel)
        if not count:
            require(
                version in text,
                f"{name} carries neither {sentinel} nor {version}",
            )
            report["stamped"][name] = 0
            continue
        path.write_text(text.replace(sentinel, version))
        report["stamped"][name] = count
    return report


def bump(root: Path, version: str) -> dict[str, object]:
    """Change the single authored number; nothing else in the tree moves."""
    check_release(version)
    previous = read_authored(root)
    (root / VERSION_FILE).write_text(f"{version}\n")
    return {"previous": previous, "version": version, "files_changed": [VERSION_FILE]}


def _metadata_version(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        require(len(names) == 1, f"{path.name} must contain exactly one METADATA")
        text = archive.read(names[0]).decode()
    match = re.search(r"^Version: (.+)$", text, re.M)
    require(match is not None, f"{path.name} has no Version field")
    return match.group(1).strip()


def _sdist_version(path: Path) -> str:
    with tarfile.open(path) as archive:
        member = next(m for m in archive.getmembers() if m.name.endswith("PKG-INFO"))
        text = archive.extractfile(member).read().decode()
    match = re.search(r"^Version: (.+)$", text, re.M)
    require(match is not None, f"{path.name} has no Version field")
    return match.group(1).strip()


def _npm_version(path: Path) -> tuple[str, bool]:
    with tarfile.open(path) as archive:
        member = next(
            m for m in archive.getmembers() if m.name.endswith("package/package.json")
        )
        manifest = json.loads(archive.extractfile(member).read())
    return str(manifest.get("version")), bool(manifest.get("private"))


def _oci_label(path: Path, tag: str) -> str:
    """Read the version label from any config document inside the archive."""
    with tarfile.open(path) as archive:
        for member in archive.getmembers():
            if not member.isfile() or member.size > 8_000_000:
                continue
            if not member.name.endswith((".json", ".jsonl")) and "blobs/" not in member.name:
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            try:
                document = json.loads(handle.read())
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            labels = (document.get("config") or {}).get("Labels") if isinstance(document, dict) else None
            if isinstance(labels, dict) and OCI_LABEL in labels:
                return str(labels[OCI_LABEL])
    raise VersionStateError(f"{path.name}: no {OCI_LABEL} label found for {tag}")


def artifact_version(path: Path) -> tuple[str, dict[str, object]]:
    """Read the version an artifact carries, by format."""
    if path.suffix == ".whl":
        return _metadata_version(path), {}
    if path.name.endswith((".tar.gz", ".tgz")):
        try:
            version, private = _npm_version(path)
            return version, {"private": private}
        except (StopIteration, KeyError, json.JSONDecodeError):
            return _sdist_version(path), {}
    if path.name.endswith((".tar", ".oci.tar")):
        return _oci_label(path, path.name), {}
    raise VersionStateError(f"Unsupported artifact: {path.name}")


def guard(artifacts: list[Path], expected: str | None) -> list[dict[str, object]]:
    """Fail closed on any artifact that carries a placeholder instead of a release."""
    checked = []
    for path in artifacts:
        require(path.is_file(), f"Missing artifact: {path}")
        version, extra = artifact_version(path)
        require(
            PLACEHOLDER.search(version) is None and "+" not in version,
            f"{path.name} carries the tree placeholder {version!r}; stamp from "
            f"{VERSION_FILE} before publishing",
        )
        require(RELEASE.match(version) is not None, f"{path.name}: not a release: {version}")
        if expected is not None:
            require(version == expected, f"{path.name}: {version} != expected {expected}")
        checked.append({"artifact": path.name, "version": version, **extra})
    require(checked, "No artifacts named")
    return checked


def main(argv: list[str] | None = None) -> int:
    """Run one version-state command."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "bump", "stamp", "guard"):
        command = commands.add_parser(name)
        command.add_argument("--root", type=Path, default=Path.cwd())
    commands.choices["bump"].add_argument("version")
    commands.choices["stamp"].add_argument("version")
    commands.choices["guard"].add_argument("artifacts", nargs="+", type=Path)
    commands.choices["guard"].add_argument("--expect")
    options = parser.parse_args(argv)
    try:
        root = options.root.resolve(strict=True)
        if options.command == "check":
            result = check(root)
        elif options.command == "bump":
            result = bump(root, options.version)
        elif options.command == "stamp":
            result = stamp(root, options.version)
        else:
            result = guard(options.artifacts, options.expect)
        print(json.dumps(result, indent=2))
        return 0
    except (VersionStateError, OSError, json.JSONDecodeError, KeyError) as error:
        print(f"version-state: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
