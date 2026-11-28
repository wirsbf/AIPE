#!/usr/bin/env python3
"""Create the Debian 13 boot-failure fixture from a pinned Debian cloud image."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qemu-sandbox"))
from fstab_mvp import FAULT, MOUNT_POINT, READY, guestfish


SEED_NAME = "debian-13-nocloud-amd64-20261123-2671.qcow2"
SEED_URL = f"https://cloud.debian.org/images/cloud/trixie/20261123-2671/{SEED_NAME}"
SEED_SHA512 = (
    "cdc40a201a083c4d7bb67c79406a641abc633cd11cbf61909fbc1d6f7a1cf1582c0"
    "dbdaa0acf3a30e7ec90443c7319ab35fc586cfe39e71de49800ac86bb41b3"
)
UNIT_NAME = "aipe-fixture-ready.service"


def prepare(seed, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix=".fstab-fixture-", dir=output.parent) as directory:
        scratch = Path(directory)
        image = scratch / "fixture.qcow2"
        if seed is None:
            subprocess.run(
                ["curl", "--fail", "--show-error", "--silent", "--location", "--retry", "2",
                 "--output", str(image), SEED_URL], check=True, timeout=600,
            )
        else:
            if not seed.is_file():
                raise ValueError("Expected a regular Debian seed image file")
            shutil.copyfile(seed, image)
        with image.open("rb") as source:
            if hashlib.file_digest(source, "sha512").hexdigest() != SEED_SHA512:
                raise ValueError("The Debian seed image does not match the pinned SHA-512")

        fstab = scratch / "fstab"
        grub = scratch / "grub.cfg"
        unit = scratch / UNIT_NAME
        guestfish(image, "download", "/etc/fstab", str(fstab), ":",
                  "download", "/boot/grub/grub.cfg", str(grub))
        fstab.write_text(fstab.read_text().rstrip("\n") + "\n" + FAULT + "\n")
        grub_config, count = re.subn(
            r"(^[ \t]*linux(?:efi)?[ \t]+[^\n]+)$",
            r"\1 systemd.show_status=1 systemd.firstboot=off",
            grub.read_text(), flags=re.MULTILINE,
        )
        if count == 0:
            raise ValueError("Expected a Linux boot entry in the Debian seed image")
        grub.write_text(grub_config)
        unit.write_text(
            "[Unit]\n"
            "Description=AIPE fixture local filesystems check\n"
            "Requires=local-fs.target\n"
            "After=local-fs.target\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart=/usr/bin/echo {READY}\n"
            "StandardOutput=tty\n"
            "TTYPath=/dev/ttyS0\n"
        )
        unit_path = f"/etc/systemd/system/{UNIT_NAME}"
        guestfish(
            image, "upload", str(fstab), "/etc/fstab", ":",
            "upload", str(grub), "/boot/grub/grub.cfg", ":",
            "mkdir-p", MOUNT_POINT, ":",
            "upload", str(unit), unit_path, ":",
            "mkdir-p", "/etc/systemd/system/multi-user.target.wants", ":",
            "ln-s", unit_path, f"/etc/systemd/system/multi-user.target.wants/{UNIT_NAME}", ":",
            "sync", writable=True,
        )
        image.chmod(0o444)
        os.link(image, output)
    print(f"Prepared {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seed", type=Path, help="Reuse a local copy of the pinned Debian image")
    args = parser.parse_args()
    try:
        prepare(args.seed, args.output.resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Fixture preparation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
