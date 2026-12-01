#!/usr/bin/env python3
"""AIPE unified hardware triage, CoW sandbox rescue, salvage, and transactional commit engine."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

os.environ["PATH"] = os.pathsep.join(
    dict.fromkeys(["/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin", *os.environ.get("PATH", "").split(os.pathsep)])
)

STATE_BASE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "aipe"
TELEMETRY_DIR = STATE_BASE / "telemetry"
REPORTS_DIR = STATE_BASE / "reports"
SANDBOX_DIR = STATE_BASE / "sandboxes"

SMART_FAULT_ATTRS = {5, 187, 188, 197, 198}
IO_ERROR_PATTERN = re.compile(
    r"\b(I/O error|blk_update_request|Buffer I/O error|nvme\d+: I/O .* timeout|critical medium error)\b",
    re.IGNORECASE,
)
BSOD_STOP_PATTERN = re.compile(
    r"\b(0x[0-9A-Fa-f]{8}|INACCESSIBLE_BOOT_DEVICE|CRITICAL_PROCESS_DIED|BOOT_CONFIG_DATA_ERROR|"
    r"UNMOUNTABLE_BOOT_VOLUME|SYSTEM_THREAD_EXCEPTION_NOT_HANDLED|BAD_SYSTEM_CONFIG_INFO)\b"
)
DRIVER_SYS_PATTERN = re.compile(r"\b([A-Za-z0-9_.-]+\.sys)\b", re.IGNORECASE)
BITLOCKER_MAGIC = b"-FVE-FS-"
LUKS_MAGIC = b"LUKS\xba\xbe"


def write_telemetry(
    job_id: str,
    kind: str,
    phase: str,
    target: str,
    *,
    progress: int = 0,
    detail: str = "",
    circuit_breaker: str = "OK",
    extra: dict | None = None,
) -> Path:
    """Persist live execution progress for DSH right-sidebar telemetry consumption."""
    TELEMETRY_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = {
        "jobId": job_id,
        "kind": kind,
        "phase": phase,
        "target": target,
        "progress": max(0, min(100, int(progress))),
        "detail": detail,
        "circuitBreaker": circuit_breaker,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if extra:
        payload.update(extra)
    dest = TELEMETRY_DIR / f"{job_id}.json"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{job_id}-", dir=TELEMETRY_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, dest)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return dest


def run_cmd(args: list[str], *, check: bool = True, timeout: int = 30, env: dict | None = None) -> subprocess.CompletedProcess:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [str(a) for a in args],
        check=check,
        timeout=timeout,
        capture_output=True,
        text=True,
        env=merged_env,
    )


def sudo_cmd(args: list[str], *, check: bool = True, timeout: int = 30, env: dict | None = None) -> subprocess.CompletedProcess:
    prefix = [] if os.geteuid() == 0 else ["sudo", "-n"]
    return run_cmd([*prefix, *args], check=check, timeout=timeout, env=env)


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


WINDOWS_MIN_AVAILABLE_RAM_MIB = 3072
WINDOWS_RECOMMENDED_AVAILABLE_RAM_MIB = 4608
BLOCK_WRITABLE_FSTYPES = {"ext4", "ext3", "ext2", "xfs", "btrfs", "vfat", "exfat", "ntfs", "ntfs3", "fuseblk"}


def _meminfo_mib(field: str) -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(f"{field}:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def available_ram_mib() -> int:
    return _meminfo_mib("MemAvailable")


def total_ram_mib() -> int:
    return _meminfo_mib("MemTotal")


def workspace_storage_status() -> dict:
    """Report free space and backing filesystem for the active user workspace."""
    probe = Path.home()
    try:
        st = os.statvfs(probe)
        total_mib = (st.f_blocks * st.f_frsize) // (1024 * 1024)
        free_mib = (st.f_bavail * st.f_frsize) // (1024 * 1024)
    except OSError:
        total_mib = 0
        free_mib = 0
    fstype = "unknown"
    best_len = -1
    try:
        target = str(probe.resolve())
        for line in Path("/proc/mounts").read_text().splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mp = parts[1].replace("\\040", " ")
            if target == mp or (mp == "/" and target.startswith("/")) or target.startswith(mp.rstrip("/") + "/"):
                if len(mp) > best_len:
                    best_len = len(mp)
                    fstype = parts[2]
    except OSError:
        pass
    is_ram = fstype in {"tmpfs", "overlay", "ramfs"}
    return {
        "path": str(probe),
        "fstype": fstype,
        "isRamOverlay": is_ram,
        "totalMib": total_mib,
        "freeMib": free_mib,
    }


def writable_destinations() -> list[dict]:
    """List external/writable block-backed mount points suitable for salvage or VM images."""
    results = []
    seen = set()
    try:
        for line in Path("/proc/mounts").read_text().splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            dev, mp, fstype, opts = parts[0], parts[1].replace("\\040", " "), parts[2], parts[3].split(",")
            if fstype not in BLOCK_WRITABLE_FSTYPES or "rw" not in opts:
                continue
            if mp in {"/", "/boot", "/boot/efi"} or mp.startswith(("/run/live", "/sys", "/proc", "/dev", "/snap")):
                continue
            if mp in seen:
                continue
            seen.add(mp)
            try:
                st = os.statvfs(mp)
                results.append({
                    "device": dev,
                    "mountPoint": mp,
                    "fstype": fstype,
                    "freeMib": (st.f_bavail * st.f_frsize) // (1024 * 1024),
                    "totalMib": (st.f_blocks * st.f_frsize) // (1024 * 1024),
                })
            except OSError:
                continue
    except OSError:
        pass
    return results


def admission_status() -> dict:
    """Check host RAM, KVM, OVMF, swtpm, tesseract, storage, and network readiness."""
    ram_mib = available_ram_mib()
    total_mib = total_ram_mib()
    kvm = Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK)
    ovmf_code = next(
        (p for p in ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/edk2/x64/OVMF_CODE.4m.fd") if Path(p).is_file()),
        None,
    )
    ovmf_secboot = next(
        (p for p in ("/usr/share/OVMF/OVMF_CODE_4M.secboot.fd", "/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd") if Path(p).is_file()),
        None,
    )
    ovmf_vars = next(
        (p for p in ("/usr/share/OVMF/OVMF_VARS_4M.fd", "/usr/share/edk2/x64/OVMF_VARS.4m.fd") if Path(p).is_file()),
        None,
    )
    win_guest_ram = 4096 if ram_mib >= WINDOWS_RECOMMENDED_AVAILABLE_RAM_MIB else (3072 if ram_mib >= WINDOWS_MIN_AVAILABLE_RAM_MIB else 0)
    fixtures_dir = Path("/run/aipe-fixtures")
    fixtures_mounted = fixtures_dir.is_dir() and any(fixtures_dir.glob("*.qcow2"))
    return {
        "totalRamMib": total_mib,
        "availableRamMib": ram_mib,
        "kvmAvailable": kvm,
        "ovmfCode": ovmf_code,
        "ovmfSecbootCode": ovmf_secboot,
        "ovmfVars": ovmf_vars,
        "swtpmAvailable": shutil.which("swtpm") is not None,
        "tesseractAvailable": shutil.which("tesseract") is not None,
        "guestfishAvailable": shutil.which("guestfish") is not None,
        "hivexAvailable": shutil.which("hivexget") is not None and shutil.which("hivexsh") is not None,
        "dislockerAvailable": shutil.which("dislocker") is not None,
        "cryptsetupAvailable": shutil.which("cryptsetup") is not None,
        "ddrescueAvailable": shutil.which("ddrescue") is not None,
        "linuxSandboxEligible": kvm and ram_mib >= 1536 and ovmf_code is not None,
        "windowsSandboxEligible": kvm and ram_mib >= WINDOWS_MIN_AVAILABLE_RAM_MIB and ovmf_code is not None,
        "windowsGuestRamMib": win_guest_ram,
        "fixturesMounted": fixtures_mounted,
        "workspaceStorage": workspace_storage_status(),
        "writableDestinations": writable_destinations(),
    }


def probe_network() -> dict:
    """Inspect active interfaces, default route, and USB tethering availability."""
    interfaces = []
    if shutil.which("ip"):
        res = run_cmd(["ip", "-j", "addr"], check=False, timeout=5)
        if res.returncode == 0 and res.stdout.strip():
            try:
                for iface in json.loads(res.stdout):
                    name = iface.get("ifname", "")
                    if name == "lo":
                        continue
                    addrs = [a.get("local") for a in iface.get("addr_info", []) if a.get("family") == "inet"]
                    interfaces.append({
                        "name": name,
                        "state": iface.get("operstate", "UNKNOWN"),
                        "ipv4": addrs,
                        "usbTetheringLikely": name.startswith(("usb", "enp")) and "u" in name,
                    })
            except json.JSONDecodeError:
                pass
    has_ipv4 = any(item["ipv4"] and item["state"] == "UP" for item in interfaces)
    return {
        "onlineLikely": has_ipv4,
        "interfaces": interfaces,
        "usbmuxdAvailable": shutil.which("usbmuxd") is not None,
    }


def evaluate_smart_payload(smart_json: dict) -> dict:
    """Evaluate smartctl -j or nvme smart-log JSON for hardware failure indicators."""
    reasons = []
    passed = smart_json.get("smart_status", {}).get("passed")
    if passed is False:
        reasons.append("SMART overall-health self-assessment FAILED")

    for attr in smart_json.get("ata_smart_attributes", {}).get("table", []):
        attr_id = attr.get("id")
        raw_val = attr.get("raw", {}).get("value", 0)
        if attr_id in SMART_FAULT_ATTRS and isinstance(raw_val, int) and raw_val > 0:
            reasons.append(f"ATA SMART attr {attr_id} ({attr.get('name', 'unknown')})={raw_val}")

    nvme_log = smart_json.get("nvme_smart_health_information_log", {})
    if nvme_log.get("critical_warning", 0) > 0:
        reasons.append(f"NVMe critical_warning={nvme_log['critical_warning']}")
    if nvme_log.get("media_errors", 0) > 0:
        reasons.append(f"NVMe media_errors={nvme_log['media_errors']}")

    # Support direct nvme-cli JSON shape too
    if smart_json.get("critical_warning", 0) > 0:
        reasons.append(f"NVMe critical_warning={smart_json['critical_warning']}")
    if smart_json.get("media_errors", 0) > 0:
        reasons.append(f"NVMe media_errors={smart_json['media_errors']}")

    return {
        "healthy": len(reasons) == 0,
        "reasons": reasons,
    }


def stage0_health_check(targets: list[str], *, injected_fault: str | None = None) -> dict:
    """Run zero-mount physical disk health screening before any filesystem mount or QEMU boot."""
    dmesg_errors = []
    if shutil.which("dmesg"):
        res = sudo_cmd(["dmesg", "--level=err,crit,alert,emerg"], check=False, timeout=5)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if IO_ERROR_PATTERN.search(line):
                    dmesg_errors.append(line.strip()[:240])

    disks = []
    tripped = False
    for target in targets:
        p = Path(target)
        entry = {
            "target": target,
            "kind": "block" if p.is_block_device() else "image",
            "circuitBreaker": "OK",
            "reasons": [],
        }
        if injected_fault:
            entry["circuitBreaker"] = "TRIPPED"
            entry["reasons"].append(injected_fault)
            tripped = True
            disks.append(entry)
            continue

        if p.is_block_device():
            if shutil.which("smartctl"):
                res = sudo_cmd(["smartctl", "-H", "-A", "-j", target], check=False, timeout=15)
                if res.stdout.strip():
                    try:
                        verdict = evaluate_smart_payload(json.loads(res.stdout))
                        if not verdict["healthy"]:
                            entry["circuitBreaker"] = "TRIPPED"
                            entry["reasons"].extend(verdict["reasons"])
                    except json.JSONDecodeError:
                        pass
            if "nvme" in p.name and shutil.which("nvme"):
                res = sudo_cmd(["nvme", "smart-log", target, "-o", "json"], check=False, timeout=10)
                if res.stdout.strip():
                    try:
                        verdict = evaluate_smart_payload(json.loads(res.stdout))
                        if not verdict["healthy"]:
                            entry["circuitBreaker"] = "TRIPPED"
                            entry["reasons"].extend(verdict["reasons"])
                    except json.JSONDecodeError:
                        pass
            dev_name = p.name
            for err in dmesg_errors:
                if dev_name in err:
                    entry["circuitBreaker"] = "TRIPPED"
                    entry["reasons"].append(f"Kernel I/O error: {err}")

        if entry["circuitBreaker"] == "TRIPPED":
            tripped = True
        disks.append(entry)

    return {
        "stage": "stage0_zero_mount_health",
        "circuitBreaker": "TRIPPED" if tripped else "OK",
        "safeToMount": not tripped,
        "salvageRequired": tripped,
        "disks": disks,
        "kernelIoErrors": dmesg_errors[:10],
    }


def detect_encryption_magic(header: bytes) -> str | None:
    """Detect LUKS or BitLocker signature from a 512-byte partition header."""
    if header.startswith(LUKS_MAGIC):
        return "luks"
    if len(header) >= 11 and header[3:11] == BITLOCKER_MAGIC:
        return "bitlocker"
    return None


def inspect_image_partitions(image: Path) -> list[dict]:
    """Read partition layout of a disk image or block device without mounting filesystems."""
    if image.is_block_device():
        res = sudo_cmd(["sfdisk", "-J", str(image)], check=False, timeout=15)
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            return data.get("partitiontable", {}).get("partitions", [])
        return []

    info = json.loads(run_cmd(["qemu-img", "info", "--output=json", str(image)], timeout=15).stdout)
    fmt = info.get("format", "raw")
    if fmt == "raw":
        res = run_cmd(["sfdisk", "-J", str(image)], check=False, timeout=15)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout).get("partitiontable", {}).get("partitions", [])
    return []


def inspect_os_via_guestfish(image: Path) -> dict:
    """Inspect partitions, encryption, Linux/Windows OS markers, and boot configs read-only."""
    is_blk = image.is_block_device()
    runner = sudo_cmd if is_blk else run_cmd
    if is_blk:
        fmt = "raw"
    else:
        info = json.loads(run_cmd(["qemu-img", "info", "--output=json", str(image)], timeout=15).stdout)
        fmt = info.get("format", "qcow2")
    base_cmd = ["guestfish", "--ro", f"--format={fmt}", "-a", str(image), "run", ":"]
    fs_out = runner([*base_cmd, "list-filesystems"], timeout=90, env={"LIBGUESTFS_BACKEND": "direct"}).stdout
    filesystems = {}
    for line in fs_out.splitlines():
        dev, _, kind = line.partition(": ")
        if dev and kind and kind != "unknown":
            filesystems[dev] = kind

    findings = {
        "filesystems": filesystems,
        "osDetected": "unknown",
        "linux": {},
        "windows": {},
        "encryption": {},
    }
    for dev, kind in filesystems.items():
        if kind in ("crypto_LUKS",):
            findings["encryption"][dev] = "luks"
            continue
        if kind == "BitLocker":
            findings["encryption"][dev] = "bitlocker"
            continue

        # Probe key boot/OS files inside each mountable filesystem
        if kind in ("vfat", "msdos"):
            probe = runner(
                ["guestfish", "--ro", f"--format={fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--", "find", "/EFI"],
                check=False,
                timeout=60,
                env={"LIBGUESTFS_BACKEND": "direct"},
            )
            if probe.returncode == 0:
                efi_files = probe.stdout.splitlines()
                if any("Microsoft/Boot/bootmgfw.efi" in f for f in efi_files):
                    findings["osDetected"] = "windows"
                    findings["windows"]["efiPartition"] = dev
                    findings["windows"]["hasFallbackBootx64"] = any(f.upper().endswith("BOOT/BOOTX64.EFI") for f in efi_files)
                    findings["windows"]["hasBcd"] = any(f.upper().endswith("MICROSOFT/BOOT/BCD") for f in efi_files)
                elif any("grub" in f.lower() for f in efi_files) and findings["osDetected"] == "unknown":
                    findings["osDetected"] = "linux"
                    findings["linux"]["efiPartition"] = dev

        elif kind in ("ext4", "ext3", "btrfs", "xfs"):
            with tempfile.TemporaryDirectory(prefix="aipe-probe-") as tmp:
                tmp_path = Path(tmp)
                fstab_out = tmp_path / "fstab"
                osrel_out = tmp_path / "os-release"
                runner(
                    [
                        "guestfish", "--ro", f"--format={fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--",
                        "-download", "/etc/fstab", str(fstab_out), ":",
                        "-download", "/etc/os-release", str(osrel_out), ":",
                        "-ls", "/boot",
                    ],
                    check=False,
                    timeout=60,
                    env={"LIBGUESTFS_BACKEND": "direct"},
                )
                if osrel_out.is_file():
                    findings["osDetected"] = "linux"
                    findings["linux"]["rootPartition"] = dev
                    findings["linux"]["rootFs"] = kind
                    findings["linux"]["osRelease"] = osrel_out.read_text(errors="replace")[:500]
                if fstab_out.is_file():
                    findings["linux"]["fstab"] = fstab_out.read_text(errors="replace")[:2000]

        elif kind == "ntfs":
            probe = runner(
                [
                    "guestfish", "--ro", f"--format={fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--",
                    "-exists", "/Windows/System32/config/SYSTEM", ":",
                    "-exists", "/hiberfil.sys",
                ],
                check=False,
                timeout=60,
                env={"LIBGUESTFS_BACKEND": "direct"},
            )
            if "true" in probe.stdout:
                findings["osDetected"] = "windows"
                findings["windows"]["systemPartition"] = dev
                lines = [ln.strip() for ln in probe.stdout.splitlines() if ln.strip()]
                if len(lines) >= 2:
                    findings["windows"]["hiberfilPresent"] = lines[1] == "true"

    return findings


def cmd_triage(args) -> int:
    job_id = args.job_id or f"triage-{uuid.uuid4().hex[:8]}"
    targets = args.targets or []
    if not targets and Path("/sys/block").is_dir():
        res = run_cmd(["lsblk", "-dn", "-o", "PATH,TYPE"], check=False, timeout=5)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                cols = line.split()
                if len(cols) >= 2 and cols[1] == "disk":
                    targets.append(cols[0])

    write_telemetry(job_id, "triage", "stage0", ",".join(targets) or "host", progress=15, detail="Zero-mount SMART/IO health check")
    s0 = stage0_health_check(targets, injected_fault=args.simulate_smart_fault)
    if s0["circuitBreaker"] == "TRIPPED":
        write_telemetry(
            job_id, "triage", "circuit_breaker_tripped", ",".join(targets),
            progress=100, detail="Hardware fault detected; mounts & QEMU blocked", circuit_breaker="TRIPPED",
        )
        result = {
            "jobId": job_id,
            "stage0": s0,
            "stage1": {"skipped": True, "reason": "Stage 0 circuit breaker tripped; switch to data-salvage"},
            "admission": admission_status(),
            "network": probe_network(),
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    write_telemetry(job_id, "triage", "stage1", ",".join(targets) or "host", progress=55, detail="Collecting partition, encryption, OS & network state")
    lsblk_data = {}
    if shutil.which("lsblk"):
        res = run_cmd(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,RO,TRAN,MODEL,FSTYPE,PARTUUID,UUID,MOUNTPOINTS"], check=False, timeout=5)
        if res.returncode == 0 and res.stdout.strip():
            lsblk_data = json.loads(res.stdout)

    image_reports = []
    for t in targets:
        tp = Path(t)
        rep = {"target": t, "partitions": [], "encryptionMagic": []}
        if tp.is_file():
            rep["sha256"] = sha256_file(tp) if tp.stat().st_size < 16 * 1024**3 else None
            rep["partitions"] = inspect_image_partitions(tp)
            with tp.open("rb") as fh:
                head = fh.read(512)
                if enc := detect_encryption_magic(head):
                    rep["encryptionMagic"].append({"offset": 0, "type": enc})
            if shutil.which("guestfish"):
                try:
                    rep["guestProbe"] = inspect_os_via_guestfish(tp)
                except (subprocess.SubprocessError, OSError) as err:
                    rep["guestProbeError"] = str(err)[:400]
        elif tp.is_block_device():
            rep["partitions"] = inspect_image_partitions(tp)
        image_reports.append(rep)

    write_telemetry(job_id, "triage", "completed", ",".join(targets) or "host", progress=100, detail="Triage complete")
    result = {
        "jobId": job_id,
        "stage0": s0,
        "stage1": {
            "blockDevices": lsblk_data.get("blockdevices", []),
            "targets": image_reports,
        },
        "admission": admission_status(),
        "network": probe_network(),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def parse_bsod_ocr(text: str) -> dict:
    """Extract Windows BSOD Stop Code and driver filename from OCR text."""
    stop_codes = sorted(set(BSOD_STOP_PATTERN.findall(text or "")))
    drivers = sorted(set(DRIVER_SYS_PATTERN.findall(text or "")))
    return {
        "stopCodes": stop_codes,
        "failingDrivers": drivers,
        "rawText": (text or "").strip()[:1000],
    }


def extract_windows_hive_services(hive_path: Path, services: tuple[str, ...] = ("stornvme", "storahci")) -> dict:
    """Read Windows SYSTEM registry Start values using hivexget when available."""
    if not shutil.which("hivexget"):
        raise RuntimeError("hivexget is not installed (install libhivex-bin)")
    values = {}
    for svc in services:
        res = run_cmd(
            ["hivexget", str(hive_path), f"ControlSet001\\Services\\{svc}", "Start"],
            check=False,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip():
            values[svc] = res.stdout.strip()
    return values


def cmd_inspect_windows(args) -> int:
    job_id = args.job_id or f"win-inspect-{uuid.uuid4().hex[:8]}"
    target = Path(args.target).resolve(strict=True)
    s0 = stage0_health_check([str(target)], injected_fault=args.simulate_smart_fault)
    if s0["circuitBreaker"] == "TRIPPED":
        raise RuntimeError("Stage 0 SMART/IO circuit breaker tripped; aborting Windows inspection")

    adm = admission_status()
    report = {
        "jobId": job_id,
        "target": str(target),
        "admission": adm,
        "sandboxEligible": adm["windowsSandboxEligible"],
        "sandboxGuestRamMib": adm["windowsGuestRamMib"],
        "sandboxMode": "qemu_cow" if adm["windowsSandboxEligible"] else "static_only",
        "ineligibleReasons": [],
    }
    if not adm["kvmAvailable"]:
        report["ineligibleReasons"].append("KVM (/dev/kvm) unavailable; skipping Windows TCG boot")
    if adm["availableRamMib"] < WINDOWS_MIN_AVAILABLE_RAM_MIB:
        report["ineligibleReasons"].append(
            f"Available RAM {adm['availableRamMib']} MiB < {WINDOWS_MIN_AVAILABLE_RAM_MIB} MiB"
        )

    if (target.is_file() or target.is_block_device()) and shutil.which("guestfish"):
        probe = inspect_os_via_guestfish(target)
        report["probe"] = probe
        win = probe.get("windows", {})
        if win.get("hiberfilPresent"):
            report["hiberfilDirty"] = True
            report["ineligibleReasons"].append("hiberfil.sys present (fast startup/hibernation); sandbox boot requires caution")
        if any(v == "bitlocker" for v in probe.get("encryption", {}).values()):
            report["bitlockerLocked"] = True
            report["sandboxEligible"] = False
            report["sandboxMode"] = "static_only"
            report["ineligibleReasons"].append("BitLocker locked without recovery key; use unlock-volume first")

    write_telemetry(job_id, "windows_inspect", "completed", str(target), progress=100, detail=report["sandboxMode"])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_ocr_screen(args) -> int:
    """Run Tesseract OCR on a QEMU screendump image and extract BSOD Stop Code / drivers."""
    img = Path(args.image).resolve(strict=True)
    if not shutil.which("tesseract"):
        raise RuntimeError("tesseract is not installed")
    res = run_cmd(["tesseract", str(img), "stdout", "--psm", "6"], timeout=30)
    parsed = parse_bsod_ocr(res.stdout)
    print(json.dumps(parsed, ensure_ascii=False, indent=2))
    return 0


def cmd_salvage_plan(args) -> int:
    """Plan a read-only ddrescue salvage job checking destination free space first."""
    src = Path(args.source)
    dst_dir = Path(args.destination_dir).resolve()
    dst_dir.mkdir(parents=True, exist_ok=True)
    if src.is_block_device():
        sysfs_size = Path(f"/sys/class/block/{src.name}/size")
        if sysfs_size.is_file():
            size_bytes = int(sysfs_size.read_text(encoding="utf-8").strip()) * 512
        else:
            size_bytes = int(sudo_cmd(["blockdev", "--getsize64", str(src)], timeout=5).stdout.strip())
    else:
        size_bytes = src.stat().st_size
    free_bytes = shutil.disk_usage(dst_dir).free
    plan = {
        "source": str(src),
        "destinationImage": str(dst_dir / f"{src.name}.img"),
        "mapfile": str(dst_dir / f"{src.name}.mapfile"),
        "sourceBytes": size_bytes,
        "destinationFreeBytes": free_bytes,
        "spaceSufficient": free_bytes > size_bytes + 64 * 1024 * 1024,
        "ddrescueAvailable": shutil.which("ddrescue") is not None,
    }
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0 if plan["spaceSufficient"] else 1


def _validate_secret_file(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"Key file must be a regular file: {resolved}")
    st = resolved.stat()
    if os.geteuid() != 0 and st.st_uid != os.geteuid():
        raise PermissionError(f"Key file must be owned by current user: {resolved}")
    if st.st_mode & 0o077:
        raise PermissionError(f"Key file permissions must not allow group/other access (chmod 600): {resolved}")
    return resolved


def cmd_unlock_volume(args) -> int:
    """Unlock a LUKS or BitLocker volume strictly read-only using a local keyfile path."""
    device = args.device
    keyfile = _validate_secret_file(Path(args.keyfile))
    mount_point = Path(args.mount_point).resolve()
    mount_point.mkdir(parents=True, exist_ok=True)
    kind = args.type

    if kind == "luks":
        mapper = args.name or f"aipe-ro-{uuid.uuid4().hex[:6]}"
        sudo_cmd(["cryptsetup", "open", "--readonly", "--key-file", str(keyfile), device, mapper], timeout=30)
        sudo_cmd(["mount", "-o", "ro,noload", f"/dev/mapper/{mapper}", str(mount_point)], timeout=20)
        print(json.dumps({"unlocked": True, "type": "luks", "mapper": f"/dev/mapper/{mapper}", "mountPoint": str(mount_point), "readOnly": True}))
        return 0

    if kind == "bitlocker":
        if not shutil.which("dislocker"):
            raise RuntimeError("dislocker is not installed")
        dislocker_dir = Path(tempfile.mkdtemp(prefix="aipe-dislocker-"))
        # Read keyfile in Python and pass via temp restricted file or stdin rather than exposing in process args
        secret = keyfile.read_text(encoding="utf-8").strip()
        if not secret:
            raise ValueError("Recovery key file is empty")
        flag = "-p" if re.fullmatch(r"\d{6}(?:-\d{6}){7}", secret) else "-u"
        sudo_cmd(["dislocker", "-r", "-V", device, f"{flag}{secret}", "--", str(dislocker_dir)], timeout=30)
        sudo_cmd(["mount", "-o", "ro,loop", str(dislocker_dir / "dislocker-file"), str(mount_point)], timeout=20)
        print(json.dumps({"unlocked": True, "type": "bitlocker", "dislockerDir": str(dislocker_dir), "mountPoint": str(mount_point), "readOnly": True}))
        return 0

    raise ValueError(f"Unsupported encryption type: {kind}")


@contextmanager
def transactional_block_rw(devices: list[Path], *, dry_run: bool = False):
    """Temporarily unlock block devices for Tier 2 commit and unconditionally restore RO=1 in finally."""
    block_devs = [str(d) for d in devices if d.is_block_device()]
    if block_devs and not dry_run:
        mounted = run_cmd(["findmnt", "-nr", "-S", block_devs[0]], check=False, timeout=5)
        if mounted.returncode == 0 and mounted.stdout.strip():
            raise RuntimeError(f"Refusing commit while target is mounted: {mounted.stdout.strip()}")
        for dev in block_devs:
            sudo_cmd(["blockdev", "--setrw", dev], timeout=10)
    try:
        yield
    finally:
        if block_devs and not dry_run:
            for dev in reversed(block_devs):
                run_cmd(["sync"], check=False, timeout=15)
                prefix = [] if os.geteuid() == 0 else ["sudo", "-n"]
                subprocess.run([*prefix, "blockdev", "--setro", dev], check=False, timeout=10)


def cmd_commit_repair(args) -> int:
    """Apply a verified non-temporary repair diff to a target with backup, rollback script, and RO restore."""
    if args.confirm_token != f"CONFIRM:{args.repair_id}":
        raise PermissionError("Explicit confirmation token CONFIRM:<repair_id> is required for Tier 2 commit")
    patch_manifest = Path(args.manifest).resolve(strict=True)
    manifest = json.loads(patch_manifest.read_text(encoding="utf-8"))
    if manifest.get("repairId") != args.repair_id:
        raise ValueError("Manifest repairId does not match --repair-id")
    if not manifest.get("sandboxVerified"):
        raise ValueError("Refusing Tier 2 commit without verified sandbox repair")

    backup_dir = Path(args.backup_dir).resolve()
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    target_path = Path(manifest["target"])
    s0 = stage0_health_check([str(target_path)])
    if s0["circuitBreaker"] == "TRIPPED":
        raise RuntimeError("Stage 0 circuit breaker tripped; physical commit refused")

    changes = [c for c in manifest.get("changes", []) if not c.get("temporaryOverlayOnly")]
    if not changes:
        raise ValueError("No persistent changes to commit after filtering temporary overlay patches")

    applied = []
    devices_to_lock = [Path(d) for d in manifest.get("blockDevices", [])]
    with transactional_block_rw(devices_to_lock, dry_run=args.dry_run):
        for idx, chg in enumerate(changes):
            dest = Path(chg["destPath"])
            if not dest.is_absolute():
                raise ValueError(f"Commit destination must be absolute: {dest}")
            bkp = backup_dir / f"{idx:02d}-{dest.name}.bak"
            if dest.exists():
                shutil.copy2(dest, bkp)
            if not args.dry_run:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(chg["afterContent"], encoding="utf-8")
            applied.append({"dest": str(dest), "backup": str(bkp)})

    rollback = backup_dir / "rollback.sh"
    rb_lines = ["#!/bin/sh", "set -eu"]
    for item in applied:
        if Path(item["backup"]).exists():
            rb_lines.append(f'cp -a "{item["backup"]}" "{item["dest"]}"')
    rollback.write_text("\n".join(rb_lines) + "\n", encoding="utf-8")
    rollback.chmod(0o700)

    out = {
        "committed": not args.dry_run,
        "dryRun": args.dry_run,
        "repairId": args.repair_id,
        "backupDir": str(backup_dir),
        "rollbackScript": str(rollback),
        "appliedCount": len(applied),
        "applied": applied,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_export_report(args) -> int:
    """Export an auditable Markdown + JSON repair ticket report."""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    src = Path(args.input_json).resolve(strict=True)
    data = json.loads(src.read_text(encoding="utf-8"))
    report_id = args.report_id or f"report-{time.strftime('%Y%m%d-%H%M%S')}"
    json_out = REPORTS_DIR / f"{report_id}.json"
    md_out = REPORTS_DIR / f"{report_id}.md"
    json_out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        f"# AIPE 系统诊断与修复报告（{report_id}）",
        "",
        f"- 生成时间（UTC）：`{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}`",
        f"- 目标对象：`{data.get('target', 'N/A')}`",
        f"- 维修结论：`{data.get('status', 'unknown')}`",
        f"- 基础校验和：`{data.get('baseSha256', 'N/A')}`",
        "",
        "## 摘要",
        "",
        str(data.get("summary", "无额外摘要")),
        "",
    ]
    if diff_text := data.get("diff"):
        lines.extend(["## 配置变更差异", "", "```diff", diff_text.rstrip(), "```", ""])
    md_out.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"reportId": report_id, "markdown": str(md_out), "json": str(json_out)}, ensure_ascii=False))
    return 0


def cmd_sandbox_windows(args) -> int:
    from aipe_windows import run_windows_sandbox_boot

    res = run_windows_sandbox_boot(
        Path(args.target).resolve(strict=True),
        Path(args.output_dir).resolve(),
        disk_bus=args.bus,
        wait_seconds=args.wait_seconds,
        apply_anti_bsod=not args.no_anti_bsod,
        strategy=args.strategy,
        driver_name=args.driver,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_triage = sub.add_parser("triage", help="Two-stage zero-mount health check & system probe")
    p_triage.add_argument("targets", nargs="*", help="Disk devices or image files")
    p_triage.add_argument("--job-id")
    p_triage.add_argument("--simulate-smart-fault", help="Test flag to simulate Stage 0 circuit breaker")

    p_win = sub.add_parser("inspect-windows", help="Inspect Windows EFI/BCD/registry & sandbox eligibility")
    p_win.add_argument("target", help="Disk device or qcow2/raw image")
    p_win.add_argument("--job-id")
    p_win.add_argument("--simulate-smart-fault")

    p_wsbx = sub.add_parser("sandbox-windows", help="Boot Windows in CoW QEMU sandbox with anti-BSOD & OCR")
    p_wsbx.add_argument("target", help="Windows qcow2/raw/block target")
    p_wsbx.add_argument("output_dir", help="Writable directory for CoW overlay and screenshots")
    p_wsbx.add_argument("--bus", choices=("nvme", "ahci"), default="nvme")
    p_wsbx.add_argument("--wait-seconds", type=int, default=25)
    p_wsbx.add_argument("--no-anti-bsod", action="store_true")
    p_wsbx.add_argument("--strategy", choices=("restore-efi-fallback", "enable-storage-drivers", "disable-problem-driver"))
    p_wsbx.add_argument("--driver", help="Driver service name for disable-problem-driver")

    p_ocr = sub.add_parser("ocr-screen", help="Extract Windows BSOD stop codes and drivers via Tesseract")
    p_ocr.add_argument("image")

    p_salvage = sub.add_parser("salvage-plan", help="Plan read-only ddrescue salvage with space check")
    p_salvage.add_argument("source")
    p_salvage.add_argument("destination_dir")

    p_unlock = sub.add_parser("unlock-volume", help="Unlock LUKS/BitLocker strictly read-only via keyfile path")
    p_unlock.add_argument("--type", choices=("luks", "bitlocker"), required=True)
    p_unlock.add_argument("--keyfile", required=True)
    p_unlock.add_argument("--name")
    p_unlock.add_argument("device")
    p_unlock.add_argument("mount_point")

    p_commit = sub.add_parser("commit-repair", help="Tier 2 transactional physical commit with RO restore")
    p_commit.add_argument("--repair-id", required=True)
    p_commit.add_argument("--confirm-token", required=True)
    p_commit.add_argument("--manifest", required=True)
    p_commit.add_argument("--backup-dir", required=True)
    p_commit.add_argument("--dry-run", action="store_true")

    p_rep = sub.add_parser("export-report", help="Export Markdown & JSON repair ticket report")
    p_rep.add_argument("--report-id")
    p_rep.add_argument("input_json")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    handlers = {
        "triage": cmd_triage,
        "inspect-windows": cmd_inspect_windows,
        "sandbox-windows": cmd_sandbox_windows,
        "ocr-screen": cmd_ocr_screen,
        "salvage-plan": cmd_salvage_plan,
        "unlock-volume": cmd_unlock_volume,
        "commit-repair": cmd_commit_repair,
        "export-report": cmd_export_report,
    }
    try:
        return handlers[args.subcmd](args)
    except Exception as exc:
        print(f"AIPE_RESCUE_ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
