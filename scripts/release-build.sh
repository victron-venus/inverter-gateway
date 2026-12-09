#!/usr/bin/env bash
# Build local artifacts without publishing or deploying. Dependencies must be installed.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="${1:?Usage: release-build.sh X.Y.Z [nightly|beta|rc]}"
CHANNEL="${2:-rc}"
python3 scripts/check-release-version.py "$VERSION" "$CHANNEL"
mkdir -p release-output
cargo build --locked --release
PACKAGE_VERSION=$(python3 scripts/release_version_adapter.py "$VERSION" "$CHANNEL")
binary_version=$(target/release/inverter-gateway --version)
# Keep release identity case-sensitive when a caller exported BASHOPTS=nocasematch.
shopt -u nocasematch
if [[ "$binary_version" != "inverter-gateway $PACKAGE_VERSION" ]]; then
  printf 'release-build: unexpected binary version: %s\n' "$binary_version" >&2
  exit 1
fi
python3 scripts/write_binary_build_metadata.py target/release/inverter-gateway release-output/build-info.json
tar -czf "release-output/inverter-gateway-$(uname -s)-$(uname -m).tar.gz" -C target/release inverter-gateway -C "$PWD/release-output" build-info.json
