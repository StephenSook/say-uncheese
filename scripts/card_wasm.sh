#!/usr/bin/env bash
# Run with no arguments to refresh the public file. CI only compares it.
set -euo pipefail
cd "$(dirname "$0")/../crates/card-core"
target=wasm32-unknown-unknown
toolchain=1.100.1
if [[ "${1:-}" == --local ]]; then
  toolchain="${2:?provide an installed Rust version}"
  shift 2
fi
[[ $# == 0 || ( $# == 1 && $1 == --check ) ]] || exit 2
# Keep build directories and the local registry path out of panic messages.
crate=$(pwd -P)
export RUSTFLAGS="--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo --remap-path-prefix=$crate=/card-core -C strip=symbols"
rustup run "$toolchain" cargo build --locked --release --lib --target "$target" \
  --no-default-features --features browser --target-dir target
built="target/$target/release/card_core.wasm"
public=../../web/public/card-core.wasm
test -s "$built"
if [[ "${1:-}" == --check ]]; then
  cmp "$built" "$public"
  echo "Browser card renderer matches Rust $toolchain"
else
  cp "$built" "$public"
  echo "Wrote $public with Rust $toolchain"
fi
