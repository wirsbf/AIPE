#!/bin/sh
set -eu

repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output=${1:-"$repo/build"}
mkdir -p -- "$output"
output=$(CDPATH= cd -- "$output" && pwd)
temp_iso=$(mktemp "$output/.aipe-live.XXXXXX.iso")
trap 'rm -f -- "$temp_iso"' EXIT

docker build -q --build-arg "BUILDER_BASE=${AIPE_BUILDER_BASE:-debian:trixie-slim}" \
    -t aipe-live-builder:trixie "$repo/iso-builder"
set --
if [ -n "${AIPE_BUILD_CACHE:-}" ]; then
    set -- --mount "type=volume,src=$AIPE_BUILD_CACHE,dst=/work/cache"
fi
docker run --rm --privileged "$@" \
    --mount "type=bind,src=$repo,dst=/src,readonly" \
    --mount "type=bind,src=$temp_iso,dst=/output.iso" \
    --workdir /work aipe-live-builder:trixie sh -ec '
        cp -a /src/iso-builder/auto /src/iso-builder/config .
        find config -name .gitkeep -type f -delete
        find config -mindepth 1 -depth -type d -empty -delete
        install -D -m 755 /src/qemu-sandbox/fstab_mvp.py config/includes.chroot/usr/local/bin/aipe-fstab-mvp
        install -D -m 755 /src/iso-builder/run-fixture-demo.sh config/includes.chroot/usr/local/lib/aipe/run-fixture-demo
        mkdir -p config/includes.chroot/etc/systemd/system/multi-user.target.wants
        ln -s ../aipe-fixture-demo.service config/includes.chroot/etc/systemd/system/multi-user.target.wants/
        chmod +x auto/config
        lb config
        lb build
        cat live-image-amd64.hybrid.iso > /output.iso
    '
chmod 644 "$temp_iso"
mv -f -- "$temp_iso" "$output/aipe-live-amd64.iso"
printf 'Built %s\n' "$output/aipe-live-amd64.iso"
