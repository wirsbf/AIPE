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
LINUX_COMMAND = re.compile(r"^[ \t]*linux(?:efi)?[ \t]+/boot/[^\r\n]+", re.MULTILINE)
ROOT_PARTUUID = re.compile(r"(?<!\S)root=PARTUUID=([0-9a-fA-F-]{36})(?=\s|$)")
MISSING_ROOT = "3e3e7e23-8cc9-4cba-842c-535c467cea98"
READY = "AIPE_FIXTURE_LOCAL_FS_OK"
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
FAULT_LABELS = {"fstab": "emergency.target", "grub": "GRUB missing kernel", "initramfs": "initramfs missing root"}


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


def inspect_fstab(base, output, evidence):
    config = output / "fstab.before"
    filesystems = guestfish(
        base, "download", "/etc/fstab", str(config), ":", "list-filesystems", capture_output=True,
    ).stdout.splitlines()
    if not evidence or MOUNT_POINT not in evidence or config.read_text().splitlines().count(FAULT) != 1:
        raise ValueError("Expected one AIPE fstab entry matching the observed mount failure")
    uuid_commands = []
    for filesystem in filesystems:
        device, _, kind = filesystem.partition(": ")
        if kind and kind != "unknown":
            uuid_commands.extend(("vfs-uuid", device, ":"))
    if not uuid_commands:
        raise ValueError("Could not inspect the filesystems attached to the test system")
    uuids = guestfish(base, *uuid_commands[:-1], capture_output=True).stdout.lower().splitlines()
    if MISSING_UUID in uuids:
        raise ValueError("The fstab UUID exists on the test disk")
    return {
        "boot_error": evidence, "fstab_entry": FAULT, "mount_point": MOUNT_POINT,
        "missing_uuid": MISSING_UUID, "matching_filesystem": None,
    }


def amend_fstab(original, mount_point):
    lines = original.splitlines(keepends=True)
    matches = [
        index for index, line in enumerate(lines)
        if line.rstrip("\n") == FAULT and line.split()[1] == mount_point
    ]
    if len(matches) != 1:
        raise ValueError("Expected exactly one matching AIPE fixture fstab entry")
    index = matches[0]
    lines[index:index + 1] = [
        "# AIPE fixture: disabled unavailable required mount\n",
        "# " + lines[index],
    ]
    return "".join(lines)


def inspect_grub(base, output, evidence):
    config = output / "grub.cfg.before"
    boot_files = set(guestfish(
        base, "download", GRUB_CONFIG, str(config), ":", "ls", "/boot",
        capture_output=True,
    ).stdout.splitlines())
    original = config.read_text()
    pairs = {
        (f"/boot/vmlinuz-{initrd.removeprefix('initrd.img-')}", f"/boot/{initrd}")
        for initrd in GRUB_INITRD_ENTRY.findall(original)
        if initrd in boot_files and f"vmlinuz-{initrd.removeprefix('initrd.img-')}" in boot_files
    }
    configured = {entry[1] for entry in GRUB_LINUX_ENTRY.findall(original)}
    if not evidence or GRUB_MISSING_KERNEL not in evidence or GRUB_MISSING_KERNEL not in configured:
        raise ValueError("Expected an AIPE GRUB kernel reference matching the observed failure")
    if len(pairs) != 1 or Path(GRUB_MISSING_KERNEL).name in boot_files:
        raise ValueError("Expected one installed kernel matching the GRUB initrd")
    kernel, initrd = pairs.pop()
    return {
        "boot_error": evidence, "missing_kernel": GRUB_MISSING_KERNEL,
        "kernel_path": kernel, "initrd_path": initrd,
    }


def amend_grub(original, kernel):
    return GRUB_LINUX_ENTRY.sub(
        lambda entry: entry[1] + (kernel if entry[2] == GRUB_MISSING_KERNEL else entry[2]),
        original,
    )


def configured_roots(config):
    return {
        partuuid.lower()
        for command in LINUX_COMMAND.findall(config)
        for partuuid in ROOT_PARTUUID.findall(command)
    }


def replace_root(config, previous, target):
    def update(command):
        return ROOT_PARTUUID.sub(
            lambda root: f"root=PARTUUID={target}" if root[1].lower() == previous else root[0],
            command[0],
        )

    amended = LINUX_COMMAND.sub(update, config)
    if amended == config:
        raise ValueError("The expected root=PARTUUID argument was not found in the GRUB linux entries")
    return amended


def inspect_initramfs(base, output, evidence):
    config = output / "grub.cfg.before"
    fstab = output / "fstab.root-source"
    partuuid, filesystem = guestfish(
        base, "part-get-gpt-guid", "/dev/sda", "1", ":", "vfs-type", "/dev/sda1", ":",
        "download", GRUB_CONFIG, str(config), ":", "download", "/etc/fstab", str(fstab),
        capture_output=True,
    ).stdout.strip().splitlines()
    partuuid = partuuid.lower()
    roots = [
        fields[0] for line in fstab.read_text().splitlines()
        if (fields := line.split()) and not line.lstrip().startswith("#")
        and len(fields) >= 2 and fields[1] == "/"
    ]
    if (
        filesystem != "ext4" or roots != [f"PARTUUID={partuuid}"] or partuuid == MISSING_ROOT
        or configured_roots(config.read_text()) != {MISSING_ROOT}
        or not evidence or MISSING_ROOT not in evidence
    ):
        raise ValueError("Boot evidence, GRUB root argument, and the inspected root partition do not match the fixture")
    return {
        "initramfs_alert": evidence,
        "configured_root_partuuid": MISSING_ROOT,
        "root_partition": "/dev/sda1", "partuuid": partuuid, "filesystem": filesystem,
        "fstab_root": roots[0],
    }


def amend_initramfs(original, partuuid):
    return replace_root(original, MISSING_ROOT, partuuid)


REPAIRS = {
    "fstab": (inspect_fstab, amend_fstab, "/etc/fstab", "mount_point"),
    "grub": (inspect_grub, amend_grub, GRUB_CONFIG, "kernel_path"),
    "initramfs": (inspect_initramfs, amend_initramfs, GRUB_CONFIG, "partuuid"),
}


def repair_fixture(case, base, overlay, output, evidence, agent):
    inspect_fixture, amend, guest_path, target_field = REPAIRS[case]
    config_name = Path(guest_path).name

    def inspect():
        return inspect_fixture(base, output, evidence)

    def repair(report, target):
        if target != report[target_field]:
            raise ValueError(f"The requested {target_field} does not match the inspected value")
        original = (output / f"{config_name}.before").read_text()
        amended = amend(original, target)
        if amended == original:
            raise ValueError("The expected fixture configuration was not changed")
        apply_repair(overlay, output, guest_path, original, amended)
        return {"scope": "disposable qcow2 overlay", target_field: target, "diff": f"{config_name}.diff"}

    if agent:
        agent(case, inspect, repair, evidence, output / "agent.jsonl")
    else:
        report = inspect()
        repair(report, report[target_field])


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


def initramfs_failure(contents):
    if "Linux version " not in contents:
        return None
    return next(
        (line.strip() for line in contents.splitlines()
         if f"ALERT!  PARTUUID={MISSING_ROOT} does not exist" in line
         or f"ALERT! PARTUUID={MISSING_ROOT} does not exist" in line),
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
                    return evidence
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


def run_demo(base, output, accel, timeout, case="fstab", agent=None):
    validate_base(base)
    firmware = ovmf_firmware()
    output.mkdir()
    original_hash = checksum(base)
    accelerators = ["-accel", "kvm", "-accel", "tcg"] if accel == "auto" else ["-accel", accel]
    fault_evidence = {"fstab": fstab_failure, "grub": grub_failure, "initramfs": initramfs_failure}[case]
    reproduced = None
    try:
        for name, expect_fault in (("broken", True), ("repaired", False), ("fresh", True)):
            overlay = output / f"{name}.qcow2"
            log = output / f"{name}.log"
            create_overlay(base, overlay)
            if not expect_fault:
                repair_fixture(case, base, overlay, output, reproduced, agent)
            print(f"Booting {name} fixture", flush=True)
            observed = wait_for_boot(overlay, log, firmware, accelerators, fault_evidence, expect_fault, timeout)
            if name == "broken":
                reproduced = observed
            target = FAULT_LABELS[case] if expect_fault else "multi-user.target"
            print(f"{name}: {target} verified", flush=True)
    finally:
        final_hash = checksum(base)
        (output / "base.sha256").write_text(f"before {original_hash}\nafter  {final_hash}\n")
        if final_hash != original_hash:
            raise RuntimeError("The fixture base image changed")
    print(f"Base SHA-256 unchanged: {final_hash}", flush=True)
    if agent:
        print("AIPE_AGENT_BOOT_VERIFIED", flush=True)
    print(f"AIPE_{case.upper()}_MVP_PASS", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path, help="Debian 13 fixture made by prepare-linux-fixture.py")
    parser.add_argument("output", type=Path, help="A new directory for disposable overlays and logs")
    parser.add_argument("--case", choices=FAULT_LABELS, default="fstab")
    parser.add_argument("--agent", action="store_true", help="Use the model to diagnose and request the overlay repair")
    parser.add_argument("--accel", choices=("auto", "kvm", "tcg"), default="auto")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds allowed per boot")
    args = parser.parse_args()
    try:
        agent = None
        if args.agent:
            agent_path = Path(__file__).resolve().parents[1] / "agent-core"
            if not agent_path.is_dir():
                agent_path = Path("/usr/local/lib/aipe")
            sys.path.insert(0, str(agent_path))
            from aipe_agent import run_agent
            agent = run_agent
        run_demo(args.base.resolve(strict=True), args.output.resolve(), args.accel, args.timeout, args.case, agent)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"AIPE_{args.case.upper()}_MVP_FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
