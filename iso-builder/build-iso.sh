#!/bin/sh
set -eu

repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
desktop=${AIPE_DESKTOP:-console}
case "$desktop" in
    console|gnome) ;;
    *) printf 'Unknown desktop profile: %s\n' "$desktop" >&2; exit 2 ;;
esac
valid_version() {
    case "$1" in
        *[!0-9.]*) return 1 ;;
    esac
    printf "%s" "$1" | grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
}
version=${AIPE_VERSION:-}
if [ -z "$version" ]; then
    tag=$(git -C "$repo" describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' 2>/dev/null || :)
    version=${tag#v}
    valid_version "$version" || version=0.0.0
elif ! valid_version "$version"; then
    printf 'Invalid AIPE_VERSION: %s\n' "$version" >&2
    exit 2
fi
output=${1:-"$repo/build"}
mkdir -p -- "$output"
output=$(CDPATH= cd -- "$output" && pwd)
temp_iso=$(mktemp "$output/.aipe-live.XXXXXX.iso")
trap 'rm -f -- "$temp_iso"' EXIT

builder="aipe-live-builder:trixie-$desktop"
docker build -q --target "$desktop" --network "${AIPE_DOCKER_BUILD_NETWORK:-default}" \
    --build-arg HTTP_PROXY --build-arg HTTPS_PROXY --build-arg NO_PROXY \
    --build-arg "BUILDER_BASE=${AIPE_BUILDER_BASE:-debian:trixie-slim}" -t "$builder" "$repo/iso-builder"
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
    --env "AIPE_VERSION=$version" \
    --workdir /work "$builder" sh -ec '
        cp -a /src/iso-builder/auto /src/iso-builder/config .
        find config -name .gitkeep -type f -delete
        find config -mindepth 1 -depth -type d -empty -delete
        install -D -m 755 /src/qemu-sandbox/linux_mvp.py config/includes.chroot/usr/local/bin/aipe-linux-mvp
        install -D -m 755 /src/qemu-sandbox/aipe_rescue.py config/includes.chroot/usr/local/lib/aipe/aipe_rescue.py
        install -D -m 644 /src/qemu-sandbox/aipe_windows.py config/includes.chroot/usr/local/lib/aipe/aipe_windows.py
        mkdir -p config/includes.chroot/usr/local/bin
        ln -s ../lib/aipe/aipe_rescue.py config/includes.chroot/usr/local/bin/aipe-rescue
        if [ "$AIPE_DESKTOP" = gnome ]; then
            gnome=/src/iso-builder/gnome
            root=config/includes.chroot
            cp "$gnome/desktop.list.chroot" config/package-lists/
            cp "$gnome/maintenance.list.chroot" config/package-lists/
            for app in "$gnome"/maintenance-apps/*.desktop; do
                install -D -m 644 "$app" "$root/usr/share/applications/${app##*/}"
            done
            install -D -m 755 "$gnome/0300-desktop-settings.hook.chroot" config/hooks/live/0300-desktop-settings.hook.chroot
            install -D -m 644 "$gnome/aipe-chromium.conf" "$root/etc/chromium.d/aipe-fullscreen"
            install -D -m 644 "$gnome/session-keyring.sh" "$root/usr/local/lib/aipe/session-keyring.sh"
            install -D -m 755 "$gnome/aipe-install" "$root/usr/local/lib/aipe/aipe-install"
            install -D -m 755 "$gnome/aipe-update" "$root/usr/local/bin/aipe-update"
            install -D -m 644 "$gnome/aipe-update.desktop" "$root/usr/share/applications/aipe-update.desktop"
            install -D -m 755 /src/tools/aipe-usb.py "$root/usr/local/bin/aipe-usb"
            install -D -m 755 "$gnome/aipe-clip" "$root/usr/local/bin/aipe-clip"
            install -D -m 644 "$gnome/aipe-clip.desktop" "$root/usr/share/applications/aipe-clip.desktop"
            install -D -m 644 "$gnome/aipe-clip.svg" "$root/usr/share/icons/hicolor/scalable/apps/aipe-clip.svg"
            install -D -m 644 "$gnome/aipe-update.service" "$root/etc/systemd/user/aipe-update.service"
            install -D -m 644 "$gnome/aipe-update.timer" "$root/etc/systemd/user/aipe-update.timer"
            mkdir -p "$root/etc/systemd/user/timers.target.wants" "$root/usr/local/share/aipe"
            ln -s ../aipe-update.timer "$root/etc/systemd/user/timers.target.wants/aipe-update.timer"
            printf "%s\n" "$AIPE_VERSION" > "$root/usr/local/share/aipe/version"
            mkdir -p "$root/opt/aipe"
            cp -a /opt/aipe/deepseek-harness "$root/opt/aipe/"
            if [ -d /opt/aipe/plugins ]; then
                cp -a /opt/aipe/plugins "$root/opt/aipe/"
            fi
            harness=/src/iso-builder/deepseek-harness
            desktop_runtime="$root/opt/aipe/deepseek-harness"
            chmod 4755 "$desktop_runtime/chrome-sandbox"
            # Override the shipped web profile template with the AIPE profile declaring our local plugins.
            install -m 644 "$harness/aipe-profile.json" "$desktop_runtime/aipe-profile.json"
            install -D -m 644 "$desktop_runtime/resources/icon.png" \
                "$root/usr/share/icons/hicolor/512x512/apps/deepseek-harness.png"
            install -D -m 755 "$gnome/aipe-harness-desktop" "$root/usr/local/bin/aipe-harness-desktop"
            install -D -m 755 "$gnome/dsh" "$root/usr/local/bin/dsh"
            install -D -m 644 "$gnome/AGENTS.md" "$root/etc/skel/.dsh/AGENTS.md"
            install -D -m 644 "$harness/aipe-profile.json" "$root/etc/skel/.dsh/profiles/desktop/package.json"
            printf '[]\n' > "$root/etc/skel/.dsh/profiles/desktop/cordis.patch.yml"
            printf 'packages:\n  - .\n\nnodeLinker: hoisted\nautoInstallPeers: false\n' > "$root/etc/skel/.dsh/profiles/desktop/pnpm-workspace.yaml"
            chmod 644 "$root/etc/skel/.dsh/profiles/desktop/package.json" \
                "$root/etc/skel/.dsh/profiles/desktop/cordis.patch.yml" \
                "$root/etc/skel/.dsh/profiles/desktop/pnpm-workspace.yaml"
            install -D -m 644 "$gnome/deepseek-harness.desktop" "$root/usr/share/applications/deepseek-harness.desktop"
            install -D -m 755 "$gnome/aipe-workbuddy" "$root/usr/local/bin/aipe-workbuddy"
            install -D -m 644 "$gnome/workbuddy.desktop" "$root/usr/share/applications/workbuddy.desktop"
            install -D -m 644 "$gnome/workbuddy.svg" "$root/usr/share/icons/hicolor/scalable/apps/workbuddy.svg"
            install -D -m 644 "$gnome/monitors.xml" "$root/etc/xdg/monitors.xml"
            install -D -m 644 "$gnome/20-aipe-gnome.conf" "$root/etc/live/config.conf.d/20-aipe-gnome.conf"
            install -D -m 644 "$gnome/99-aipe-readonly.rules" "$root/etc/udev/rules.d/99-aipe-readonly.rules"
            install -D -m 644 "$gnome/mount_options.conf" "$root/etc/udisks2/mount_options.conf"
            install -D -m 644 "$gnome/10-aipe-dock" "$root/etc/dconf/db/local.d/10-aipe-dock"
            install -D -m 644 "$gnome/10-aipe-mounts" "$root/etc/dconf/db/local.d/10-aipe-mounts"
            install -D -m 644 "$gnome/20-aipe-appearance" "$root/etc/dconf/db/local.d/20-aipe-appearance"
            install -D -m 644 "$gnome/30-aipe-favorites" "$root/etc/dconf/db/local.d/30-aipe-favorites"
            install -D -m 644 "$gnome/30-aipe-input" "$root/etc/dconf/db/local.d/30-aipe-input"
            install -D -m 644 "$gnome/40-aipe-maintenance" "$root/etc/dconf/db/local.d/40-aipe-maintenance"
            for rime_config in "$gnome"/rime/*.custom.yaml; do
                install -D -m 644 "$rime_config" "$root/etc/skel/.config/ibus/rime/${rime_config##*/}"
            done
            install -D -m 644 "$gnome/30-aipe-wallpaper" "$root/etc/dconf/db/local.d/30-aipe-wallpaper"
            install -D -m 644 "$gnome/aipe-wallpaper.png" "$root/usr/share/backgrounds/aipe/aipe-wallpaper.png"
            install -D -m 644 "$gnome/plymouthd.conf" "$root/etc/plymouth/plymouthd.conf"
            install -D -m 644 "$gnome/initramfs-modules" "$root/etc/initramfs-tools/modules"
            install -D -m 755 "$gnome/initramfs-usb-tools-hook" "$root/etc/initramfs-tools/hooks/aipe-usb-tools"
            install -D -m 755 "$gnome/initramfs-self-upgrade" "$root/etc/initramfs-tools/scripts/live-premount/aipe-self-upgrade"
            install -D -m 755 "$gnome/initramfs-persistence-rw" "$root/etc/initramfs-tools/scripts/live-realpremount/aipe-persistence-rw"
            install -D -m 755 "$gnome/aipe-usb-persist" "$root/usr/local/lib/aipe/aipe-usb-persist"
            install -D -m 644 "$gnome/aipe-usb-persist.service" "$root/etc/systemd/system/aipe-usb-persist.service"
            mkdir -p "$root/etc/systemd/system/multi-user.target.wants"
            ln -s ../aipe-usb-persist.service "$root/etc/systemd/system/multi-user.target.wants/"
            mkdir -p "$root/usr/share/plymouth/themes"
            cp -a "$gnome/plymouth/aipe-twilight" "$root/usr/share/plymouth/themes/"
            install -D -m 644 /dev/stdin "$root/etc/gai.conf" <<'EOF'
precedence ::ffff:0:0/96  100
EOF
            install -D -m 755 /dev/stdin "$root/etc/profile.d/aipe-path.sh" <<'EOF'
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export NODE_OPTIONS="--dns-result-order=ipv4first"
export NODE_USE_ENV_PROXY=1
EOF
            install -D -m 644 /dev/stdin "$root/etc/environment.d/50-aipe-path.conf" <<'EOF'
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
NODE_OPTIONS=--dns-result-order=ipv4first
NODE_USE_ENV_PROXY=1
EOF
            mkdir -p "$root/etc/skel/.config" "$root/etc/skel/Documents/deepseek-harness/default-workspace"
            chmod 755 "$root/etc/skel/.config"
            printf "%s\n" "XDG_DOCUMENTS_DIR=\"\$HOME/Documents\"" > "$root/etc/skel/.config/user-dirs.dirs"
            chmod 644 "$root/etc/skel/.config/user-dirs.dirs"
            tar -xJf "$gnome/desktop-profile.tar.xz" -C "$root/"
            if [ -f "$root/usr/share/icons/Colloid/apps/scalable/deepseek.svg" ] && [ -d "$root/usr/share/icons/AIPE-Live/scalable/apps" ]; then
                install -D -m 644 "$root/usr/share/icons/Colloid/apps/scalable/deepseek.svg" \
                    "$root/usr/share/icons/AIPE-Live/scalable/apps/deepseek-harness.svg"
            fi
            if [ -d "$root/usr/share/icons/AIPE-Live/scalable/apps" ]; then
                install -D -m 644 "$gnome/workbuddy.svg" \
                    "$root/usr/share/icons/AIPE-Live/scalable/apps/workbuddy.svg"
                install -D -m 644 "$gnome/aipe-clip.svg" \
                    "$root/usr/share/icons/AIPE-Live/scalable/apps/aipe-clip.svg"
            fi
            install -D -m 644 "$gnome/aipe-fixtures.service" "$root/etc/systemd/system/aipe-fixtures.service"
            mkdir -p "$root/etc/systemd/system/graphical.target.wants"
            ln -s ../aipe-fixtures.service "$root/etc/systemd/system/graphical.target.wants/"
            if [ -d /desktop-profile ]; then
                cp -a /desktop-profile/. "$root/"
            fi
            if [ -f "$root/usr/share/icons/AIPE-Live/index.theme" ]; then
                sed -i "s/^Icon=.*/Icon=deepseek-harness/" "$root/usr/share/applications/deepseek-harness.desktop"
            elif [ -f "$root/usr/share/icons/hicolor/scalable/apps/deepseek-harness-desktop-rounded.svg" ]; then
                sed -i "s/^Icon=.*/Icon=deepseek-harness-desktop-rounded/" \
                    "$root/usr/share/applications/deepseek-harness.desktop"
            fi
            install -D -m 644 "$root/usr/share/applications/deepseek-harness.desktop" \
                "$root/etc/xdg/autostart/deepseek-harness.desktop"
            if [ ! -f "$root/etc/dconf/profile/user" ]; then
                mkdir -p "$root/etc/dconf/profile"
                printf "%s\n" user-db:user system-db:local > "$root/etc/dconf/profile/user"
            fi
        fi
        chmod +x auto/config
        if [ "$AIPE_DESKTOP" = gnome ]; then
            lb config --archive-areas "main non-free-firmware" \
                --bootappend-live "boot=live components locales=zh_CN.UTF-8 quiet splash plymouth.use-simpledrm vt.global_cursor_default=0 loglevel=3" \
                --chroot-squashfs-compression-type zstd --chroot-squashfs-compression-level 15
        else
            install -D -m 755 /src/iso-builder/run-fixture-demo.sh config/includes.chroot/usr/local/lib/aipe/run-fixture-demo
            mkdir -p config/includes.chroot/etc/systemd/system/multi-user.target.wants
            ln -s ../aipe-fixture-demo.service config/includes.chroot/etc/systemd/system/multi-user.target.wants/
            lb config
        fi
        lb build
        optical=live-image-amd64.hybrid.iso
        xorriso -osirrox on -indev "$optical" -extract /boot/grub/efi.img efi-usb.img
        xorriso -padding 0 -indev "$optical" -outdev /output.iso \
            -boot_image any replay -boot_image any partition_offset=16 \
            -append_partition 2 0xef efi-usb.img -boot_image any appended_part_as=gpt \
            -changes_pending yes -commit -end

        # Trim xorriso write padding outside the GPT backup header.
        layout=$(xorriso -indev /output.iso -report_system_area plain)
        sectors=$(printf "%s\n" "$layout" | sed -n "s/^ISO image size\/512 : \([0-9][0-9]*\)$/\1/p")
        test -n "$sectors"
        image_bytes=$((sectors * 512))
        size=$(/usr/bin/stat -c %s /output.iso)
        test "$size" -ge "$image_bytes"
        truncate -s "$image_bytes" /output.iso
    '
chmod 644 "$temp_iso"
mv -f -- "$temp_iso" "$output/aipe-live-amd64.iso"
printf 'Built %s\n' "$output/aipe-live-amd64.iso"
