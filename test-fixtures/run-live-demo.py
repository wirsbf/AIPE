#!/usr/bin/env python3
"""Boot the AIPE ISO under UEFI and verify a Linux boot repair inside Debian Live."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qemu-sandbox"))
from linux_mvp import FAULT_LABELS, checksum, ovmf_firmware, validate_base


def boot_live(iso, base, log, timeout, case):
    if not iso.is_file():
        raise ValueError("Expected the AIPE Live ISO image file")
    validate_base(base)
    code, vars_template = ovmf_firmware()
    base_hash = checksum(base)
    log.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aipe-live-") as scratch:
        scratch = Path(scratch)
        share = scratch / "share"
        share.mkdir()
        shutil.copyfile(base, share / "base.qcow2")
        (share / "case").write_text(f"{case}\n")
        variables = scratch / "live.vars.fd"
        shutil.copyfile(vars_template, variables)
        command = [
            "qemu-system-x86_64", "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-m", "4096", "-smp", "4", "-display", "none", "-serial", "stdio",
            "-monitor", "none", "-nic", "none", "-no-reboot",
            "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
            "-drive", f"if=pflash,format=raw,file={variables}",
            "-drive", f"if=none,id=liveiso,media=cdrom,readonly=on,file={str(iso).replace(',', ',,')}",
            "-device", "ide-cd,drive=liveiso,bus=ide.2,bootindex=1",
            "-smbios", "type=1,product=AIPE-QEMU-Fixture",
            "-virtfs", f"local,path={share},mount_tag=aipe_fixture,security_model=none,readonly=on",
        ]
        with log.open("xb") as serial:
            subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=serial, stderr=subprocess.STDOUT,
                timeout=timeout, check=True,
            )
    contents = log.read_text(errors="replace")
    for marker in (
        "AIPE_LIVE_SYSTEM Debian GNU/Linux 13",
        f"broken: {FAULT_LABELS[case]} verified",
        "repaired: multi-user.target verified",
        f"fresh: {FAULT_LABELS[case]} verified",
        f"Base SHA-256 unchanged: {base_hash}",
        f"AIPE_{case.upper()}_MVP_PASS",
        "AIPE_LIVE_DEMO_PASS",
    ):
        if marker not in contents:
            raise RuntimeError(f"Missing verification marker {marker!r}")
    if checksum(base) != base_hash:
        raise RuntimeError("The host fixture image changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("log", type=Path, help="A new file for the Live serial log")
    parser.add_argument("--case", choices=FAULT_LABELS, default="fstab")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    try:
        boot_live(args.iso.resolve(), args.fixture.resolve(), args.log.resolve(), args.timeout, args.case)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Live integration failed: {error}. Serial log: {args.log}", file=sys.stderr)
        return 1
    print(f"Debian Live {args.case} integration passed. Serial log: {args.log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
