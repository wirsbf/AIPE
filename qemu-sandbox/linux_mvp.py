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
ROOT_ALERT = re.compile(r"\bALERT!\s+PARTUUID=([0-9a-fA-F-]{36}) does not exist\b")
GRUB_ALERT = re.compile(r"\berror: file [`'\"](/boot/[A-Za-z0-9_.+-]+)['`\"] not found\b")
MOUNT_ALERT = re.compile(r"\bDependency failed for .*? - (/(?:mnt|media)/[^\s]+)\.$")
MISSING_ROOT = "3e3e7e23-8cc9-4cba-842c-535c467cea98"
READY = "AIPE_FIXTURE_LOCAL_FS_OK"
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
FAULT_LABELS = {"fstab": "emergency.target", "grub": "GRUB missing kernel", "initramfs": "initramfs missing root"}


def _detect_linux_mounts(image, mode):
    """Detect root (and optional /boot or /boot/efi) partitions for single or multi-partition Linux."""
    info = json.loads(subprocess.check_output(
        ["qemu-img", "info", "--output=json", str(image)], timeout=15,
    ))
    raw_fmt = info.get("format", "qcow2")
    probe = subprocess.run(
        ["guestfish", "--ro", f"--format={raw_fmt}", "-a", str(image), "run", ":", "list-filesystems"],
        check=True, timeout=90, capture_output=True, text=True,
        env={**os.environ, "LIBGUESTFS_BACKEND": "direct"},
    ).stdout.splitlines()
    fs_map = {}
    for line in probe:
        dev, _, kind = line.partition(": ")
        if dev and kind and kind != "unknown":
            fs_map[dev] = kind
    if fs_map.get("/dev/sda1") == "ext4" and len(fs_map) == 1:
        return [f"/dev/sda1:/:{mode}:ext4"], "/dev/sda", "1", "/dev/sda1", raw_fmt

    mounts = []
    root_dev, root_part_num = None, "1"
    for dev, kind in fs_map.items():
        if kind in ("ext4", "ext3", "btrfs", "xfs"):
            has_etc = subprocess.run(
                ["guestfish", "--ro", f"--format={raw_fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--", "exists", "/etc/fstab"],
                check=False, timeout=45, capture_output=True, text=True,
                env={**os.environ, "LIBGUESTFS_BACKEND": "direct"},
            )
            if "true" in has_etc.stdout:
                root_dev = dev
                mounts.insert(0, f"{dev}:/:{mode}:{kind}")
                match = re.search(r"(\d+)$", dev)
                if match:
                    root_part_num = match.group(1)
            else:
                has_grub = subprocess.run(
                    ["guestfish", "--ro", f"--format={raw_fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--", "exists", "/grub/grub.cfg"],
                    check=False, timeout=45, capture_output=True, text=True,
                    env={**os.environ, "LIBGUESTFS_BACKEND": "direct"},
                )
                if "true" in has_grub.stdout:
                    mounts.append(f"{dev}:/boot:{mode}:{kind}")
    for dev, kind in fs_map.items():
        if kind in ("vfat", "msdos"):
            mounts.append(f"{dev}:/boot/efi:{mode}")
    if not mounts:
        mounts = [f"/dev/sda1:/:{mode}:ext4"]
    return mounts, "/dev/sda", root_part_num, root_dev or "/dev/sda1", raw_fmt


def guestfish(image, *commands, writable=False, timeout=120, capture_output=False):
    mode = "rw" if writable else "ro"
    mounts, _disk, _part_num, _root_dev, fmt = _detect_linux_mounts(image, mode)
    mount_args = [arg for spec in mounts for arg in ("-m", spec)]
    return subprocess.run(
        ["guestfish", f"--{mode}", f"--format={fmt}", "-a", str(image), *mount_args, "--", *commands],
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
        raise ValueError("Expected a regular qcow2 image file")
    details = json.loads(subprocess.check_output(
        ["qemu-img", "info", "-f", "qcow2", "--output=json", str(base)], timeout=15,
    ))
    qcow2 = details.get("format-specific", {}).get("data", {})
    if details.get("backing-filename") or qcow2.get("data-file"):
        raise ValueError("The image must be a standalone qcow2 image")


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
    alert = MOUNT_ALERT.search(evidence or "")
    if not alert or ".." in Path(alert[1]).parts:
        raise ValueError("The failure did not identify a mount under /mnt or /media")
    entries = [
        (line, fields) for line in config.read_text().splitlines()
        if len(fields := line.split("#", 1)[0].split()) == 6 and fields[1] == alert[1]
    ]
    if len(entries) != 1 or not re.fullmatch(r"UUID=[0-9a-fA-F-]+", entries[0][1][0]):
        raise ValueError("Expected one local UUID mount matching the observed failure")
    entry, fields = entries[0]
    missing_uuid = fields[0].removeprefix("UUID=").lower()
    uuid_commands = []
    for filesystem in filesystems:
        device, _, kind = filesystem.partition(": ")
        if kind and kind != "unknown":
            uuid_commands.extend(("vfs-uuid", device, ":"))
    if not uuid_commands:
        raise ValueError("Could not inspect the filesystems attached to the test system")
    uuids = guestfish(base, *uuid_commands[:-1], capture_output=True).stdout.lower().splitlines()
    if missing_uuid in uuids:
        raise ValueError("The fstab UUID exists on the test disk")
    return {
        "boot_error": evidence, "fstab_entry": entry, "mount_point": alert[1],
        "missing_uuid": missing_uuid, "uuid_present": False, "matching_filesystem": None,
    }


def amend_fstab(original, report, strategy):
    lines = original.splitlines(keepends=True)
    matches = [
        index for index, line in enumerate(lines)
        if line.rstrip("\n") == report["fstab_entry"]
    ]
    if len(matches) != 1:
        raise ValueError("Expected exactly one matching AIPE fixture fstab entry")
    index = matches[0]
    if strategy == "mount-nofail":
        entry, separator, comment = lines[index].partition("#")
        fields = entry.split()
        options = [option for option in fields[3].split(",") if option not in {"fail", "nofail"}]
        fields[3] = ",".join([*options, "nofail"])
        suffix = f" {separator}{comment.rstrip()}" if separator else ""
        lines[index] = "\t".join(fields) + suffix + "\n"
    else:
        lines[index:index + 1] = ["# AIPE: unavailable UUID mount\n", "# " + lines[index]]
    return "".join(lines)


def inspect_grub(base, output, evidence):
    config = output / "grub.cfg.before"
    boot_files = set(guestfish(
        base, "download", GRUB_CONFIG, str(config), ":", "ls", "/boot",
        capture_output=True,
    ).stdout.splitlines())
    original = config.read_text()
    pairs = installed_boot_pairs(original, boot_files)
    configured = {entry[1] for entry in GRUB_LINUX_ENTRY.findall(original)}
    alert = GRUB_ALERT.search(evidence or "")
    if not alert or alert[1] not in configured:
        raise ValueError("Expected a GRUB kernel reference matching the observed failure")
    if len(pairs) != 1 or Path(alert[1]).name in boot_files:
        raise ValueError("Expected one installed kernel matching the GRUB initrd")
    kernel, initrd = pairs.pop()
    return {
        "boot_error": evidence, "missing_kernel": alert[1],
        "kernel_path": kernel, "initrd_path": initrd,
    }


def installed_boot_pairs(config, boot_files):
    return {
        (f"/boot/vmlinuz-{initrd.removeprefix('initrd.img-')}", f"/boot/{initrd}")
        for initrd in GRUB_INITRD_ENTRY.findall(config)
        if initrd in boot_files and f"vmlinuz-{initrd.removeprefix('initrd.img-')}" in boot_files
    }


def amend_grub(original, report, _strategy):
    return GRUB_LINUX_ENTRY.sub(
        lambda entry: entry[1] + (report["kernel_path"] if entry[2] == report["missing_kernel"] else entry[2]),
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
    _mounts, root_disk, root_part_num, root_dev, _fmt = _detect_linux_mounts(base, "ro")
    partuuid, filesystem, *boot_files = guestfish(
        base, "part-get-gpt-guid", root_disk, root_part_num, ":", "vfs-type", root_dev, ":",
        "download", GRUB_CONFIG, str(config), ":", "download", "/etc/fstab", str(fstab), ":", "ls", "/boot",
        capture_output=True,
    ).stdout.strip().splitlines()
    partuuid = partuuid.lower()
    roots = [
        fields[0] for line in fstab.read_text().splitlines()
        if (fields := line.split()) and not line.lstrip().startswith("#")
        and len(fields) >= 2 and fields[1] == "/"
    ]
    alert = ROOT_ALERT.search(evidence or "")
    original = config.read_text()
    if (not alert or filesystem not in ("ext4", "ext3", "xfs", "btrfs") or roots != [f"PARTUUID={partuuid}"]
            or partuuid == alert[1].lower() or configured_roots(original) != {alert[1].lower()}):
        raise ValueError("Boot evidence, GRUB root argument, and the inspected root partition disagree")
    pairs = installed_boot_pairs(original, set(boot_files))
    version = next(iter(pairs))[0].removeprefix("/boot/vmlinuz-") if len(pairs) == 1 else ""
    return {
        "initramfs_alert": evidence,
        "configured_root_partuuid": alert[1].lower(),
        "root_partition": root_dev, "partuuid": partuuid, "filesystem": filesystem,
        "fstab_root": roots[0], "kernel_version": version,
    }


def amend_initramfs(original, report, _strategy):
    return replace_root(original, report["configured_root_partuuid"], report["partuuid"])


REPAIRS = {
    "fstab": (inspect_fstab, amend_fstab, "/etc/fstab", "mount_point"),
    "grub": (inspect_grub, amend_grub, GRUB_CONFIG, "kernel_path"),
    "initramfs": (inspect_initramfs, amend_initramfs, GRUB_CONFIG, "partuuid"),
}

STRATEGIES = {
    "fstab": ("mount-nofail", "disable-mount"),
    "grub": ("restore-kernel-path", "regenerate-grub"),
    "initramfs": ("restore-root-partuuid", "rebuild-initramfs"),
}


def inspect_repair(case, base, output, evidence):
    inspect_fixture, _, _, _ = REPAIRS[case]
    report = inspect_fixture(base, output, evidence)
    strategies = STRATEGIES[case]
    if case == "initramfs" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]*", report["kernel_version"]):
        strategies = strategies[:1]
    plan = {"case": case, "evidence": report, "strategies": strategies}
    (output / "inspection.json").write_text(json.dumps(plan, indent=2) + "\n")
    return plan


def regenerate_grub(base, original, report):
    generated = guestfish(
        base, "sh", "GRUB_DISABLE_OS_PROBER=true /usr/sbin/grub-mkconfig",
        capture_output=True,
    ).stdout
    kernels = {entry[1] for entry in GRUB_LINUX_ENTRY.findall(generated)}
    roots = configured_roots(generated)
    if kernels != {report["kernel_path"]} or not roots or roots != configured_roots(original):
        raise ValueError("The regenerated GRUB config does not match the inspected kernel and root entries")
    if f"/boot/{Path(report['initrd_path']).name}" not in generated:
        raise ValueError("The regenerated GRUB config did not include the inspected initrd")
    status_args = [arg for arg in ("systemd.show_status=1", "systemd.firstboot=off") if arg in original]
    if status_args:
        generated = LINUX_COMMAND.sub(lambda line: line[0] + " " + " ".join(status_args), generated)
    return generated


def repair_fixture(case, base, overlay, output, evidence, strategy, target):
    _, amend, guest_path, target_field = REPAIRS[case]
    config_name = Path(guest_path).name
    plan = inspect_repair(case, base, output, evidence)
    report = plan["evidence"]
    if strategy not in plan["strategies"]:
        raise ValueError(f"Strategy {strategy} does not match the observed {case} boot failure")
    if target is not None and target != report[target_field]:
        raise ValueError(f"The requested {target_field} does not match the inspected value")
    original = (output / f"{config_name}.before").read_text()
    print(f"Applying repair strategy: {strategy}", flush=True)
    amended = (regenerate_grub(base, original, report) if strategy == "regenerate-grub"
               else amend(original, report, strategy))
    if amended == original:
        raise ValueError("The expected fixture configuration was not changed")
    apply_repair(overlay, output, guest_path, original, amended)
    if strategy == "rebuild-initramfs":
        guestfish(overlay, "sh", f"/usr/sbin/update-initramfs -u -k {report['kernel_version']}",
                  writable=True, timeout=240)


def fstab_failure(contents):
    if "Reached target emergency.target" not in contents:
        return None
    return next(
        (line.strip() for line in contents.splitlines()
         if MOUNT_ALERT.search(line.strip())),
        None,
    )


def grub_failure(contents):
    if "Linux version " in contents:
        return None
    return next(
        (line.strip() for line in contents.splitlines()
         if GRUB_ALERT.search(line)),
        None,
    )


def initramfs_failure(contents):
    if "Linux version " not in contents:
        return None
    return next(
        (line.strip() for line in contents.splitlines()
         if ROOT_ALERT.search(line)),
        None,
    )


def boot_fault(contents):
    for case, probe in (("fstab", fstab_failure), ("grub", grub_failure), ("initramfs", initramfs_failure)):
        if evidence := probe(contents):
            return case, evidence
    return None


def wait_for_boot(overlay, log, firmware, accelerators, expected_case, timeout, *, capture=False):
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
                ready = (READY in contents or "Reached target local-fs.target" in contents) and (
                    "Reached target multi-user.target" in contents
                )
                if capture:
                    # Stop at interactive prompts without diagnosing the boot failure.
                    if (ready or emergency or "Press any key to continue" in contents or "(initramfs)" in contents
                            or machine.poll() is not None):
                        return
                    time.sleep(0.25)
                    continue
                observed = boot_fault(contents)
                if (expected_case and ready) or (not expected_case and (emergency or observed)):
                    raise RuntimeError(f"Guest reached the wrong boot target, see {log}")
                if expected_case and observed:
                    if expected_case != observed[0]:
                        raise RuntimeError(f"Expected {expected_case}, observed {observed[0]}, see {log}")
                    print(observed[1], flush=True)
                    return observed
                if not expected_case and ready:
                    return
                if machine.poll() is not None:
                    raise RuntimeError(f"QEMU exited before the expected boot target, see {log}")
                time.sleep(0.25)
            if not capture:
                raise RuntimeError(f"Timed out waiting for the expected boot target, see {log}")
        finally:
            if machine.poll() is None:
                machine.terminate()
                try:
                    machine.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    machine.kill()


def collect_evidence(base, output, log):
    fstab = output / "fstab.txt"
    grub = output / "grub.cfg"
    facts = guestfish(
        base, "list-filesystems", ":", "-part-get-gpt-guid", "/dev/sda", "1", ":",
        "-download", "/etc/fstab", str(fstab), ":", "-download", GRUB_CONFIG, str(grub), ":",
        "-ls", "/boot", capture_output=True,
    ).stdout.splitlines()
    filesystems = {}
    for line in facts:
        device, _, kind = line.partition(": ")
        if re.fullmatch(r"/dev/sda[0-9]+", device) and kind != "unknown":
            uuid_output = guestfish(base, "-vfs-uuid", device, capture_output=True).stdout.strip()
            filesystems[device] = {"type": kind, "uuid": uuid_output}
    def read_config(path, limit):
        if not path.exists():
            return ""
        with path.open(errors="replace") as handle:
            return handle.read(limit)

    config = read_config(grub, 64 * 1024)
    return {
        "serial_tail": ANSI_ESCAPE.sub("", log.read_text(errors="replace"))[-5000:],
        "fstab": read_config(fstab, 4000),
        "grub_boot_entries": [line.strip()[:400] for line in config.splitlines()
                              if re.match(r"\s*(linux|initrd)(?:efi)?\s", line)][:20],
        "boot_files": [line for line in facts if line.startswith(("vmlinuz", "initrd"))][:30],
        "filesystems": filesystems,
        "partition_1_gpt_id": next((line.lower() for line in facts if re.fullmatch(r"[\da-fA-F-]{36}", line)), None),
    }


def run_demo(base, output, accel, timeout, case, strategy, target, capture, expected_sha256):
    validate_base(base)
    firmware = ovmf_firmware()
    original_hash = checksum(base)
    if expected_sha256 and original_hash != expected_sha256:
        raise ValueError("The image has changed since evidence collection")
    output.mkdir()
    accelerators = ["-accel", "kvm", "-accel", "tcg"] if accel == "auto" else ["-accel", accel]

    def boot(name, overlay, expected_case):
        print(f"Booting {name} fixture", flush=True)
        result = wait_for_boot(overlay, output / f"{name}.log", firmware, accelerators, expected_case, timeout)
        target = FAULT_LABELS[result[0]] if result else "multi-user.target"
        print(f"{name}: {target} verified", flush=True)
        return result

    try:
        broken = output / "broken.qcow2"
        create_overlay(base, broken)
        if capture:
            log = output / "broken.log"
            wait_for_boot(broken, log, firmware, accelerators, None, timeout, capture=True)
            try:
                evidence = collect_evidence(base, output, log)
            except (subprocess.SubprocessError, OSError) as error:
                evidence = {"serial_tail": ANSI_ESCAPE.sub("", log.read_text(errors="replace"))[-5000:],
                            "filesystem_inspection_error": str(error)[:500]}
            evidence["base_sha256"] = original_hash
            (output / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
        else:
            _, evidence = boot("broken", broken, case)
            repaired = output / "repaired.qcow2"
            create_overlay(base, repaired)
            repair_fixture(case, base, repaired, output, evidence, strategy, target)
            boot("repaired", repaired, None)
            fresh = output / "fresh.qcow2"
            create_overlay(base, fresh)
            if boot("fresh", fresh, case)[1] != evidence:
                raise RuntimeError("Fresh overlay did not reproduce the original boot failure")
    finally:
        final_hash = checksum(base)
        (output / "base.sha256").write_text(f"before {original_hash}\nafter  {final_hash}\n")
        if final_hash != original_hash:
            raise RuntimeError("The fixture base image changed")
    print(f"Base SHA-256 unchanged: {final_hash}", flush=True)
    if capture:
        print("AIPE_EVIDENCE_COLLECTED", flush=True)
        return
    print(f"AIPE_{case.upper()}_MVP_PASS", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path, help="Standalone Debian 13 UEFI qcow2 image")
    parser.add_argument("output", type=Path, help="A new directory for disposable overlays and logs")
    parser.add_argument("--case", choices=FAULT_LABELS, default="fstab")
    parser.add_argument("--collect-evidence", action="store_true", help="Collect raw boot and disk facts without a repair")
    parser.add_argument("--strategy", choices=[name for choices in STRATEGIES.values() for name in choices])
    parser.add_argument("--target", help="Mount path, kernel path, or root PARTUUID confirmed from the evidence")
    parser.add_argument("--expected-sha256", help="Digest captured during the prior evidence collection")
    parser.add_argument("--accel", choices=("auto", "kvm", "tcg"), default="auto")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds allowed per boot")
    args = parser.parse_args()
    if args.collect_evidence and any((args.strategy, args.target, args.expected_sha256)):
        parser.error("Evidence collection does not take repair arguments")
    if not args.collect_evidence and args.strategy not in STRATEGIES[args.case]:
        parser.error("Choose an explicit strategy for the requested case")
    if args.expected_sha256 and (not re.fullmatch(r"[0-9a-f]{64}", args.expected_sha256) or not args.target):
        parser.error("A prior inspection digest requires a valid SHA-256 and an explicit target")
    try:
        run_demo(args.base.resolve(strict=True), args.output.resolve(), args.accel, args.timeout,
                 args.case, args.strategy, args.target, args.collect_evidence, args.expected_sha256)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"AIPE_{args.case.upper()}_MVP_FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
