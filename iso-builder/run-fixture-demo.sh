#!/bin/sh
set -eu

work=$(mktemp -d /var/tmp/aipe-fixture.XXXXXX)
mkdir "$work/share"
trap '
    status=$?
    set +e
    if [ "$status" -ne 0 ]; then
        for log in "$work"/run/*.log; do
            if [ -f "$log" ]; then
                printf "\n%s\n" "$(basename -- "$log")"
                tail -n 60 -- "$log"
            fi
        done
        printf "AIPE_LIVE_DEMO_FAIL (%s)\n" "$status"
    fi
    systemctl --no-block poweroff
' EXIT
mount -t 9p -o ro,trans=virtio,version=9p2000.L aipe_fixture "$work/share"
fixture_case=fstab
if [ -f "$work/share/case" ]; then
    IFS= read -r fixture_case < "$work/share/case"
fi
cp --sparse=always "$work/share/base.qcow2" "$work/base.qcow2"
umount "$work/share"
chmod 444 "$work/base.qcow2"

. /etc/os-release
test "$ID:$VERSION_ID:$VERSION_CODENAME" = debian:13:trixie
printf 'AIPE_LIVE_SYSTEM %s\n' "$PRETTY_NAME"
case "$fixture_case" in
    fstab) strategy=disable-mount ;;
    grub) strategy=restore-kernel-path ;;
    initramfs) strategy=restore-root-partuuid ;;
    *) exit 2 ;;
esac
aipe-linux-mvp --case "$fixture_case" --strategy "$strategy" "$work/base.qcow2" "$work/run"
printf 'AIPE_LIVE_DEMO_PASS\n'
