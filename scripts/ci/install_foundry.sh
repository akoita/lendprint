#!/usr/bin/env bash
# Install Foundry in CI from its release tarball, verified against a pinned SHA-256.
#
# Replaces foundry-rs/foundry-toolchain: its foundryup step kept failing to download the
# release's attestation file on GitHub runners, even after a retry.
# Usage: FOUNDRY_VERSION=v1.11.0 scripts/ci/install_foundry.sh
set -euo pipefail

version="${FOUNDRY_VERSION:?set FOUNDRY_VERSION, for example v1.11.0}"

# SHA-256 of foundry_<version>_linux_amd64.tar.gz. Add a line when the pin in
# .tool-versions and the workflows moves.
declare -A SHA256=(
  [v1.11.0]=efd0d8fedb6d8d07c33a66ce3743fe146b63d5f7f673f3e5b77538a0e9088b99
)
sha="${SHA256[$version]:-}"
if [ -z "$sha" ]; then
  echo "No pinned SHA-256 for Foundry $version. Add it to $0." >&2
  exit 1
fi

url="https://github.com/foundry-rs/foundry/releases/download/${version}/foundry_${version}_linux_amd64.tar.gz"
bin="$HOME/.foundry/bin"
archive="$(mktemp)"
mkdir -p "$bin"

curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o "$archive" "$url"
echo "$sha  $archive" | sha256sum -c -
tar -xzf "$archive" -C "$bin"
rm -f "$archive"

if [ -n "${GITHUB_PATH:-}" ]; then echo "$bin" >> "$GITHUB_PATH"; fi
"$bin/forge" --version
