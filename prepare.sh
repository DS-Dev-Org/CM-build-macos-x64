#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == "DS-Dev-Org/CM-build-$PLATFORM" ]]
[[ "$(git -c safe.directory="$PWD" rev-parse HEAD)" == "$SOURCE" && ! -e target ]]
export CARGO_HOME="$GITHUB_WORKSPACE/registry"
export RUSTUP_TOOLCHAIN="1.95.0-$TRIPLE"
export CARGO_INCREMENTAL=0
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --force-non-host
if [[ "$PHASE" == restore ]]; then
  rustup target add "${TRIPLE/x86_64/aarch64}" --toolchain "$RUSTUP_TOOLCHAIN"
  rustup toolchain install "1.96.0-$TRIPLE" --profile minimal --force-non-host
fi
cargo fetch --locked --target "$TRIPLE"
cargo build --locked --offline -p cargo-cm --bin cargo-cm --target-dir target/ci-workspace
name="sccache-v0.21.0-$ARCHIVE_TARGET"
dest="target/ci-tools/$name.tar.gz"
mkdir -p "$dest"
curl -fsSL --retry 2 "https://github.com/mozilla/sccache/releases/download/v0.21.0/$name.tar.gz" -o target/tool.tar.gz
python3 -I - <<'PY'
import hashlib, os
with open("target/tool.tar.gz", "rb") as f:
    if hashlib.file_digest(f,"sha256").hexdigest() != os.environ["ARCHIVE_DIGEST"]:
        raise SystemExit("sccache 摘要不符")
PY
tar -C "$dest" -xzf target/tool.tar.gz --strip-components=1 "$name/sccache"
export CM_AUTHOR_SCCACHE="$PWD/$dest/sccache"
"$CM_AUTHOR_SCCACHE" --version
python3 -I -B ../study.py
git -c safe.directory="$PWD" diff --exit-code -- crates
