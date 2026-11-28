#!/bin/sh
set -eu

repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
desktop=${AIPE_DESKTOP:-console}
case "$desktop" in
    console|gnome) ;;
    *) printf 'Unknown desktop profile: %s\n' "$desktop" >&2; exit 2 ;;
esac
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
if [ "$desktop" = gnome ] && [ -n "${AIPE_GNOME_PROFILE:-}" ]; then
    profile=$(CDPATH= cd -- "$AIPE_GNOME_PROFILE" && pwd)
    set -- "$@" --mount "type=bind,src=$profile,dst=/desktop-profile,readonly"
fi
docker run --rm --privileged "$@" \
    --mount "type=bind,src=$repo,dst=/src,readonly" \
    --mount "type=bind,src=$temp_iso,dst=/output.iso" \
    --env "AIPE_DESKTOP=$desktop" \
    --workdir /work aipe-live-builder:trixie sh -ec '
        cp -a /src/iso-builder/auto /src/iso-builder/config .
        find config -name .gitkeep -type f -delete
        find config -mindepth 1 -depth -type d -empty -delete
        install -D -m 755 /src/qemu-sandbox/linux_mvp.py config/includes.chroot/usr/local/bin/aipe-linux-mvp
        install -D -m 644 /src/agent-core/aipe_agent.py config/includes.chroot/usr/local/lib/aipe/aipe_agent.py
        ln -s aipe-linux-mvp config/includes.chroot/usr/local/bin/aipe-fstab-mvp
        install -D -m 755 /src/iso-builder/run-fixture-demo.sh config/includes.chroot/usr/local/lib/aipe/run-fixture-demo
        mkdir -p config/includes.chroot/etc/systemd/system/multi-user.target.wants
        ln -s ../aipe-fixture-demo.service config/includes.chroot/etc/systemd/system/multi-user.target.wants/
        if [ "$AIPE_DESKTOP" = gnome ]; then
            gnome=/src/iso-builder/gnome
            root=config/includes.chroot
            cp "$gnome/desktop.list.chroot" config/package-lists/
            install -D -m 755 "$gnome/0300-desktop-settings.hook.chroot" config/hooks/live/0300-desktop-settings.hook.chroot
            install -D -m 755 /src/desktop/aipe-workbench.py "$root/usr/local/bin/aipe-workbench"
            install -D -m 644 "$gnome/aipe-workbench.desktop" "$root/usr/share/applications/io.github.wirsbf.AIPE.desktop"
            install -D -m 644 "$gnome/aipe-workbench.desktop" "$root/etc/xdg/autostart/io.github.wirsbf.AIPE.desktop"
            install -D -m 644 "$gnome/monitors.xml" "$root/etc/xdg/monitors.xml"
            install -D -m 644 "$gnome/20-aipe-gnome.conf" "$root/etc/live/config.conf.d/20-aipe-gnome.conf"
            install -D -m 644 "$gnome/aipe-fixtures.service" "$root/etc/systemd/system/aipe-fixtures.service"
            install -D -m 644 "$gnome/aipe-inference.service" "$root/etc/systemd/system/aipe-inference.service"
            mkdir -p "$root/etc/systemd/system/graphical.target.wants"
            ln -s ../aipe-fixtures.service "$root/etc/systemd/system/graphical.target.wants/"
            ln -s ../aipe-inference.service "$root/etc/systemd/system/graphical.target.wants/"
            if [ -d /desktop-profile ]; then
                cp -a /desktop-profile/. "$root/"
            fi
        fi
        chmod +x auto/config
        if [ "$AIPE_DESKTOP" = gnome ]; then
            lb config --chroot-squashfs-compression-type zstd --chroot-squashfs-compression-level 7
        else
            lb config
        fi
        lb build
        cat live-image-amd64.hybrid.iso > /output.iso
    '
chmod 644 "$temp_iso"
mv -f -- "$temp_iso" "$output/aipe-live-amd64.iso"
printf 'Built %s\n' "$output/aipe-live-amd64.iso"
