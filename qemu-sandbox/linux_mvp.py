#!/usr/bin/env python3
"""Reproduce and repair an AIPE Debian boot fault using disposable overlays."""

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


MISSING_UUID = "6ecada8a-7cf5-4dfe-9119-a947918bd4b0"
MOUNT_POINT = "/mnt/aipe-required"
FAULT = f"UUID={MISSING_UUID} {MOUNT_POINT} ext4 defaults,x-systemd.device-timeout=5s 0 0"
GRUB_CONFIG = "/boot/grub/grub.cfg"
GRUB_MISSING_KERNEL = "/boot/aipe-missing-vmlinuz"
GRUB_LINUX_ENTRY = re.compile(
    r"^([ \t]*linux(?:efi)?[ \t]+)(/boot/[^ \t\r\n]+)(?=[ \t])", re.MULTILINE,
)
GRUB_INITRD_ENTRY = re.compile(r"^[ \t]*initrd(?:efi)?[ \t]+/boot/(initrd\.img-\S+)", re.MULTILINE)
READY = "AIPE_FIXTURE_LOCAL_FS_OK"
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
FAULT_LABELS = {"fstab": "emergency.target", "grub": "GRUB missing kernel"}


def guestfish(image, *commands, writable=False, timeout=120, capture_output=False):
    mode = "rw" if writable else "ro"
    return subprocess.run(
        ["guestfish", f"--{mode}", "--format=qcow2", "-a", str(image),
         "-m", f"/dev/sda1:/:{mode}:ext4", *commands],
        check=True, timeout=timeout, capture_output=capture_output, text=True,
        env={**os.environ, "LIBGUESTFS_BACKEND": "direct"},
    )


def ovmf_firmware():
    candidates = (
        ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),
        ("/usr/share/edk2/x64/OVMF_CODE.4m.fd", "/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
    )
    for code, variables in candidates:
        if Path(code).is_file() and Path(variables).is_file():
            return Path(code), Path(variables)
    raise RuntimeError("OVMF was not found. Install the ovmf or edk2-ovmf package.")


def checksum(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def validate_base(base):
    if not base.is_file():
        raise ValueError("Expected a regular AIPE fixture image file")
    details = json.loads(subprocess.check_output(
        ["qemu-img", "info", "-f", "qcow2", "--output=json", str(base)], timeout=15,
    ))
    qcow2 = details.get("format-specific", {}).get("data", {})
    if details.get("backing-filename") or qcow2.get("data-file"):
        raise ValueError("The fixture must be a standalone qcow2 image")


def create_overlay(base, overlay):
    subprocess.run(
        ["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
         "-b", str(base), str(overlay)], check=True, timeout=15,
    )


def apply_repair(overlay, output, guest_path, original, repaired):
    name = Path(guest_path).name
    repaired_path = output / f"{name}.after"
    repaired_path.write_text(repaired)
    diff = "".join(difflib.unified_diff(
        original.splitlines(keepends=True), repaired.splitlines(keepends=True),
        fromfile=f"{name}.before", tofile=f"{name}.after",
    ))
    (output / f"{name}.diff").write_text(diff)
    guestfish(overlay, "upload", str(repaired_path), guest_path, ":", "sync", writable=True)
    print(diff, end="", flush=True)


def repair_fstab(overlay, output):
    original_path = output / "fstab.before"
    guestfish(overlay, "download", "/etc/fstab", str(original_path))
    original = original_path.read_text()
    lines = original.splitlines(keepends=True)
    matches = [index for index, line in enumerate(lines) if line.rstrip("\n") == FAULT]
    if len(matches) != 1:
        raise ValueError("Expected exactly one matching AIPE fixture fstab entry")
    index = matches[0]
    lines[index:index + 1] = [
        "# AIPE fixture: disabled unavailable required mount\n",
        "# " + lines[index],
    ]
    apply_repair(overlay, output, "/etc/fstab", original, "".join(lines))


def repair_grub(overlay, output):
    original_path = output / "grub.cfg.before"
    boot_files = set(guestfish(
        overlay, "download", GRUB_CONFIG, str(original_path), ":", "ls", "/boot",
        capture_output=True,
    ).stdout.splitlines())
    original = original_path.read_text()
    candidates = {
        f"/boot/vmlinuz-{initrd.removeprefix('initrd.img-')}"
        for initrd in GRUB_INITRD_ENTRY.findall(original)
        if initrd in boot_files and f"vmlinuz-{initrd.removeprefix('initrd.img-')}" in boot_files
    }
    if len(candidates) != 1 or Path(GRUB_MISSING_KERNEL).name in boot_files:
        raise ValueError("Expected one installed kernel matching the GRUB initrd")
    kernel = candidates.pop()
    repaired = GRUB_LINUX_ENTRY.sub(
        lambda entry: entry[1] + (kernel if entry[2] == GRUB_MISSING_KERNEL else entry[2]),
        original,
    )
    if repaired == original:
        raise ValueError("Expected the AIPE missing kernel path in a GRUB linux entry")
    apply_repair(overlay, output, GRUB_CONFIG, original, repaired)


def fstab_failure(contents):
    if "Reached target emergency.target" not in contents or MISSING_UUID not in contents:
        return None
    return next(
        (line.strip() for line in contents.splitlines()
         if "Dependency failed for " in line and MOUNT_POINT in line),
        None,
    )


def grub_failure(contents):
    if "Linux version " in contents:
        return None
    return next(
        (line.strip() for line in contents.splitlines()
         if "error:" in line and GRUB_MISSING_KERNEL in line and "not found" in line),
        None,
    )


def wait_for_boot(overlay, log, firmware, accelerators, fault_evidence, expect_fault, timeout):
    code, template = firmware
    variables = log.with_suffix(".vars.fd")
    shutil.copyfile(template, variables)
    block = json.dumps({
        "driver": "qcow2", "node-name": "fixture",
        "file": {"driver": "file", "filename": str(overlay)},
    })
    command = [
        "qemu-system-x86_64", "-machine", "q35", *accelerators, "-m", "1024", "-smp", "2",
        "-display", "none", "-serial", "stdio", "-monitor", "none", "-nic", "none",
        "-no-reboot", "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
        "-drive", f"if=pflash,format=raw,file={str(variables).replace(',', ',,')}",
        "-blockdev", block, "-device", "virtio-blk-pci,drive=fixture,bootindex=1",
    ]
    with log.open("wb") as serial, subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=serial, stderr=subprocess.STDOUT,
    ) as machine:
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                contents = ANSI_ESCAPE.sub("", log.read_text(errors="replace"))
                emergency = "Reached target emergency.target" in contents
                ready = READY in contents and "Reached target multi-user.target" in contents
                evidence = fault_evidence(contents)
                if (expect_fault and ready) or (not expect_fault and (emergency or evidence)):
                    raise RuntimeError(f"Guest reached the wrong boot target, see {log}")
                if expect_fault and evidence:
                    print(evidence, flush=True)
                    return
                if not expect_fault and ready:
                    return
                if machine.poll() is not None:
                    raise RuntimeError(f"QEMU exited before the expected boot target, see {log}")
                time.sleep(0.25)
            raise RuntimeError(f"Timed out waiting for the expected boot target, see {log}")
        finally:
            if machine.poll() is None:
                machine.terminate()
                try:
                    machine.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    machine.kill()


def run_demo(base, output, accel, timeout, case="fstab"):
    validate_base(base)
    firmware = ovmf_firmware()
    output.mkdir()
    original_hash = checksum(base)
    accelerators = ["-accel", "kvm", "-accel", "tcg"] if accel == "auto" else ["-accel", accel]
    repair, fault_evidence = (repair_grub, grub_failure) if case == "grub" else (repair_fstab, fstab_failure)
    try:
        for name, expect_fault in (("broken", True), ("repaired", False), ("fresh", True)):
            overlay = output / f"{name}.qcow2"
            log = output / f"{name}.log"
            create_overlay(base, overlay)
            if not expect_fault:
                repair(overlay, output)
            print(f"Booting {name} fixture", flush=True)
            wait_for_boot(overlay, log, firmware, accelerators, fault_evidence, expect_fault, timeout)
            target = FAULT_LABELS[case] if expect_fault else "multi-user.target"
            print(f"{name}: {target} verified", flush=True)
    finally:
        final_hash = checksum(base)
        (output / "base.sha256").write_text(f"before {original_hash}\nafter  {final_hash}\n")
        if final_hash != original_hash:
            raise RuntimeError("The fixture base image changed")
    print(f"Base SHA-256 unchanged: {final_hash}", flush=True)
    print(f"AIPE_{case.upper()}_MVP_PASS", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path, help="Debian 13 fixture made by prepare-linux-fixture.py")
    parser.add_argument("output", type=Path, help="A new directory for disposable overlays and logs")
    parser.add_argument("--case", choices=FAULT_LABELS, default="fstab")
    parser.add_argument("--accel", choices=("auto", "kvm", "tcg"), default="auto")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds allowed per boot")
    args = parser.parse_args()
    try:
        run_demo(args.base.resolve(strict=True), args.output.resolve(), args.accel, args.timeout, args.case)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"AIPE_{args.case.upper()}_MVP_FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
