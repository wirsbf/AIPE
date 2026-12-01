#!/bin/sh
set -eu

# Run from the pinned Harness workspace after compiling the upstream artifacts.
target="$PWD/apps/desktop/.desktop-build/targets/linux-x64"
integration=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export DSH_DESKTOP_TARGET_PLATFORM=linux
export DSH_DESKTOP_TARGET_ARCH=x64
export DSH_DESKTOP_UNSIGNED=1
export DSH_DESKTOP_APP_ID=io.github.wirsbf.aipe.harness
export DSH_DESKTOP_BUILD_COMMIT="$(git rev-parse HEAD)"
export DSH_DESKTOP_BUILD_DIRTY=1

pnpm exec tsx apps/desktop/scripts/pack-local-packages.ts --out "$target/packed/dsh" --concurrency 4
pnpm --dir apps/desktop-host pack --pack-destination "$target/packed/dsh"
pnpm run release:pack --family vendor --out "$target/packed/vendor" --concurrency 4
mkdir -p "$target/packed/landlock"
pnpm --dir native/system run build:ts
pnpm --dir native/system/packages/entry pack --pack-destination "$target/packed/landlock"

pnpm --dir apps/desktop run prepare:runtime
pnpm --dir apps/desktop run prepare:packages
AIPE_HARNESS_PLUGIN_DIR="$integration/plugins" \
    AIPE_CCSUB_PLUGIN_DIR="${AIPE_CCSUB_PLUGIN_DIR:-/tmp/aipe-harness/ccsub}" \
    pnpm --dir apps/desktop run prepare:dsh
pnpm --dir apps/desktop exec electron-builder --config electron-builder.config.mjs \
    --linux --x64 --dir --publish never
"$target/unsigned-artifacts/linux-unpacked/resources/runtime/cli/bin/dsh" --version
