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
    r"UNMOUNTABLE_BOOT_VOLUME|SYSTEM_THREAD_EXCEPTION_NOT_HANDLED|BAD_SYSTEM_CONFIG_INFO|"
    r"CRITICAL_STRUCTURE_CORRUPTION|PAGE_FAULT_IN_NONPAGED_AREA|KERNEL_SECURITY_CHECK_FAILURE|"
    r"KMODE_EXCEPTION_NOT_HANDLED|DRIVER_IRQL_NOT_LESS_OR_EQUAL|SYSTEM_SERVICE_EXCEPTION|"
    r"BAD_POOL_CALLER|REGISTRY_ERROR|REGISTRY_FILTER_DRIVER_EXCEPTION|ACPI_BIOS_ERROR|"
    r"WHEA_UNCORRECTABLE_ERROR|CRITICAL_SERVICE_FAILED)\b"
)
DRIVER_SYS_PATTERN = re.compile(r"\b([A-Za-z0-9_.-]+\.sys)\b", re.IGNORECASE)
WINRE_TEXT_PATTERN = re.compile(
    r"(Your PC(?:/Device)? needs to be repaired|Automatic Repair|Diagnosing your PC|"
    r"Startup Repair|Choose an option|Troubleshoot|0xc0000[0-9a-f]{3}|winload\.efi)",
    re.IGNORECASE,
)
BITLOCKER_TEXT_PATTERN = re.compile(
    r"(BitLocker|Enter (?:the|your) recovery key|recovery key ID)",
    re.IGNORECASE,
)


def run_bsod_ocr(image_path: Path) -> dict:
    """Run multi-pass Tesseract OCR on a Windows/Linux console capture and extract diagnostics."""
    if not shutil.which("tesseract"):
        raise RuntimeError("tesseract is not installed")
    img = Path(image_path)
    if not img.is_file():
        raise FileNotFoundError(f"OCR image not found: {img}")

    texts: list[str] = []
    for psm in ("11", "6"):
        proc = run_cmd(["tesseract", str(img), "stdout", "-l", "eng", "--psm", psm], check=False, timeout=30)
        if proc.returncode == 0 and proc.stdout.strip():
            texts.append(proc.stdout.strip())
            if BSOD_STOP_PATTERN.search(proc.stdout) or DRIVER_SYS_PATTERN.search(proc.stdout):
                break
    parsed = parse_bsod_ocr("\n".join(dict.fromkeys(texts)))
    return {
        "ok": True,
        "image": str(img),
        "text": parsed["rawText"],
        "stopCodes": parsed["stopCodes"],
        "failingDrivers": parsed["failingDrivers"],
        "recoveryDetected": parsed["recoveryDetected"],
        "bitlockerPromptDetected": parsed["bitlockerPromptDetected"],
        "engine": "tesseract",
    }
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
    ovmf_ms_code = "/usr/share/OVMF/OVMF_CODE_4M.ms.fd" if Path("/usr/share/OVMF/OVMF_CODE_4M.ms.fd").is_file() else None
    ovmf_ms_vars = "/usr/share/OVMF/OVMF_VARS_4M.ms.fd" if Path("/usr/share/OVMF/OVMF_VARS_4M.ms.fd").is_file() else None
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
        "ovmfMsCode": ovmf_ms_code,
        "ovmfMsVars": ovmf_ms_vars,
        "swtpmAvailable": shutil.which("swtpm") is not None,
        "tesseractAvailable": shutil.which("tesseract") is not None,
        "guestfishAvailable": shutil.which("guestfish") is not None,
        "hivexAvailable": shutil.which("hivexget") is not None and shutil.which("hivexsh") is not None,
        "regedAvailable": shutil.which("reged") is not None,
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


def _gf_resolve_ci_path(runner, fmt: str, image: Path, dev: str, components: tuple[str, ...]) -> str | None:
    """Resolve a case-insensitive path inside a mounted guestfish partition without full-tree walks."""
    env = {"LIBGUESTFS_BACKEND": "direct"}
    exact = "/" + "/".join(components)
    probe = runner(
        ["guestfish", "--ro", f"--format={fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--", "-exists", exact],
        check=False, timeout=45, env=env,
    )
    if probe.returncode == 0 and probe.stdout.strip().splitlines()[:1] == ["true"]:
        return exact

    cur = ""
    for part in components:
        target = part.lower()
        ls_proc = runner(
            ["guestfish", "--ro", f"--format={fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--", "-ls", cur or "/"],
            check=False, timeout=45, env=env,
        )
        if ls_proc.returncode != 0:
            return None
        match = next((ln.strip() for ln in ls_proc.stdout.splitlines() if ln.strip().lower() == target), None)
        if not match:
            return None
        cur = f"{cur}/{match}"
    return cur or None


def inspect_os_via_guestfish(image: Path) -> dict:
    """Inspect partitions, encryption, Linux/Windows OS markers, and boot configs read-only."""
    is_blk = image.is_block_device()
    runner = sudo_cmd if is_blk else run_cmd
    if is_blk:
        fmt = "raw"
    else:
        info = json.loads(run_cmd(["qemu-img", "info", "--output=json", str(image)], timeout=15).stdout)
        fmt = info.get("format", "qcow2")
    env = {"LIBGUESTFS_BACKEND": "direct"}
    base_cmd = ["guestfish", "--ro", f"--format={fmt}", "-a", str(image), "run", ":"]
    fs_out = runner([*base_cmd, "list-filesystems"], timeout=90, env=env).stdout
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
                ["guestfish", "--ro", f"--format={fmt}", "-a", str(image), "-m", f"{dev}:/:ro", "--", "-find", "/"],
                check=False,
                timeout=60,
                env=env,
            )
            if probe.returncode == 0:
                efi_files = ["/" + ln.strip().lstrip("/") for ln in probe.stdout.splitlines() if ln.strip()]
                bootmgfw = next((f for f in efi_files if f.lower() == "/efi/microsoft/boot/bootmgfw.efi"), None)
                if bootmgfw:
                    findings["osDetected"] = "windows"
                    findings["windows"]["efiPartition"] = dev
                    findings["windows"]["bootMode"] = "uefi"
                    findings["windows"]["bootmgfwPath"] = bootmgfw
                    findings["windows"]["hasFallbackBootx64"] = any(f.upper() == "/EFI/BOOT/BOOTX64.EFI" for f in efi_files)
                    bcd_path = next((f for f in efi_files if f.lower() == "/efi/microsoft/boot/bcd"), None)
                    findings["windows"]["hasBcd"] = bcd_path is not None
                    if bcd_path:
                        findings["windows"]["bcdPath"] = bcd_path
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
                    env=env,
                )
                if osrel_out.is_file():
                    findings["osDetected"] = "linux"
                    findings["linux"]["rootPartition"] = dev
                    findings["linux"]["rootFs"] = kind
                    findings["linux"]["osRelease"] = osrel_out.read_text(errors="replace")[:500]
                if fstab_out.is_file():
                    findings["linux"]["fstab"] = fstab_out.read_text(errors="replace")[:2000]

        elif kind == "ntfs":
            hive_path = _gf_resolve_ci_path(runner, fmt, image, dev, ("Windows", "System32", "config", "SYSTEM"))
            if hive_path:
                hiber_path = _gf_resolve_ci_path(runner, fmt, image, dev, ("hiberfil.sys",))
                findings["osDetected"] = "windows"
                findings["windows"]["systemPartition"] = dev
                findings["windows"]["systemHivePath"] = hive_path
                findings["windows"]["hiberfilPresent"] = hiber_path is not None
                if hiber_path:
                    findings["windows"]["hiberfilPath"] = hiber_path
                if "efiPartition" not in findings["windows"]:
                    bios_bcd = _gf_resolve_ci_path(runner, fmt, image, dev, ("Boot", "BCD"))
                    if bios_bcd:
                        findings["windows"]["bootMode"] = "bios"
                        findings["windows"]["bcdPath"] = bios_bcd
                        findings["windows"]["hasBcd"] = True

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
            if shutil.which("guestfish"):
                try:
                    rep["guestProbe"] = inspect_os_via_guestfish(tp)
                except (subprocess.SubprocessError, OSError) as err:
                    rep["guestProbeError"] = str(err)[:400]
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
    """Extract Windows BSOD Stop Code, driver filenames, and WinRE/BitLocker phrases."""
    raw = text or ""
    stop_codes = list(dict.fromkeys(f"0x{m[2:].upper()}" if m.lower().startswith("0x") else m for m in BSOD_STOP_PATTERN.findall(raw)))
    drivers = list(dict.fromkeys(DRIVER_SYS_PATTERN.findall(raw)))
    return {
        "stopCodes": stop_codes,
        "failingDrivers": drivers,
        "recoveryDetected": bool(WINRE_TEXT_PATTERN.search(raw)),
        "bitlockerPromptDetected": bool(BITLOCKER_TEXT_PATTERN.search(raw)),
        "rawText": raw.strip()[:1000],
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
        sys_dev = win.get("systemPartition")
        hive_path = win.get("systemHivePath") or "/Windows/System32/config/SYSTEM"
        if sys_dev and shutil.which("hivexml"):
            from aipe_windows import BOOT_STORAGE_DRIVERS, _resolve_service_key, inspect_system_hive

            is_blk = target.is_block_device()
            runner = sudo_cmd if is_blk else run_cmd
            fmt = "raw" if is_blk else json.loads(run_cmd(["qemu-img", "info", "--output=json", str(target)], timeout=15).stdout).get("format", "qcow2")
            with tempfile.TemporaryDirectory(prefix="aipe-win-hive-") as tmp:
                hive_local = Path(tmp) / "SYSTEM"
                dl = runner(
                    ["guestfish", "--ro", f"--format={fmt}", "-a", str(target), "-m", f"{sys_dev}:/:ro", "--", "download", hive_path, str(hive_local)],
                    check=False, timeout=60, env={"LIBGUESTFS_BACKEND": "direct"},
                )
                if dl.returncode == 0 and hive_local.is_file():
                    if is_blk and os.geteuid() != 0:
                        sudo_cmd(["chown", f"{os.getuid()}:{os.getgid()}", str(hive_local)], check=False, timeout=10)
                    hive_info = inspect_system_hive(hive_local)
                    drv_summary = {}
                    for drv in BOOT_STORAGE_DRIVERS:
                        key, meta = _resolve_service_key(hive_info, drv)
                        if key and meta:
                            drv_summary[key] = {"start": meta["start"], "imagePath": meta["imagePath"], "hasStartOverride": meta["hasStartOverride"]}
                    report["windowsDrivers"] = {"controlSet": hive_info["controlSet"], "bootStorageDrivers": drv_summary}

    write_telemetry(job_id, "windows_inspect", "completed", str(target), progress=100, detail=report["sandboxMode"])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_ocr_screen(args) -> int:
    """Run Tesseract OCR on a QEMU screendump image and extract BSOD Stop Code / drivers."""
    img = Path(args.image).resolve(strict=True)
    parsed = run_bsod_ocr(img)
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


RO_MOUNT_OPTIONS = {
    "ext3": "ro,noload",
    "ext4": "ro,noload",
    "xfs": "ro,norecovery",
    "btrfs": "ro,rescue=nologreplay",
    "ntfs": "ro",
    "ntfs3": "ro",
    "vfat": "ro",
    "exfat": "ro",
}


def _mount_ro_filesystem(device_path: str, mount_point: Path) -> str:
    """Detect filesystem type on an unlocked/plain block device and mount strictly read-only."""
    probe = sudo_cmd(["blkid", "-s", "TYPE", "-o", "value", device_path], check=False, timeout=10)
    fstype = probe.stdout.strip().lower() if probe.returncode == 0 else ""
    opts = RO_MOUNT_OPTIONS.get(fstype, "ro")
    sudo_cmd(["mount", "-o", opts, device_path, str(mount_point)], timeout=20)
    return fstype or "unknown"


def cmd_unlock_volume(args) -> int:
    """Unlock a LUKS or BitLocker volume strictly read-only using a local keyfile path."""
    device = args.device
    keyfile = _validate_secret_file(Path(args.keyfile))
    mount_point = Path(args.mount_point).resolve()
    mount_point.mkdir(parents=True, exist_ok=True)
    kind = args.type
    mapper = args.name or f"aipe-ro-{uuid.uuid4().hex[:6]}"

    if kind == "luks":
        sudo_cmd(["cryptsetup", "open", "--readonly", "--key-file", str(keyfile), device, mapper], timeout=30)
        fstype = _mount_ro_filesystem(f"/dev/mapper/{mapper}", mount_point)
        print(json.dumps({
            "unlocked": True, "type": "luks", "mapper": f"/dev/mapper/{mapper}",
            "mountPoint": str(mount_point), "fstype": fstype, "readOnly": True,
        }))
        return 0

    if kind == "bitlocker":
        raw_bytes = keyfile.read_bytes()
        if not raw_bytes.strip():
            raise ValueError("BitLocker key file is empty")
        is_bek = keyfile.suffix.lower() == ".bek" or b"\x00" in raw_bytes
        if is_bek:
            if not shutil.which("dislocker"):
                raise RuntimeError("dislocker is required to unlock binary .bek BitLocker key files")
            dislocker_dir = Path(tempfile.mkdtemp(prefix="aipe-dislocker-"))
            try:
                sudo_cmd(["dislocker", "-r", "-V", device, "-f", str(keyfile), "--", str(dislocker_dir)], timeout=30)
                fstype = _mount_ro_filesystem(str(dislocker_dir / "dislocker-file"), mount_point)
            except Exception:
                shutil.rmtree(dislocker_dir, ignore_errors=True)
                raise
            print(json.dumps({
                "unlocked": True, "type": "bitlocker", "dislockerDir": str(dislocker_dir),
                "mountPoint": str(mount_point), "fstype": fstype, "readOnly": True,
            }))
            return 0

        if not shutil.which("cryptsetup"):
            raise RuntimeError("cryptsetup is required for zero-argv BitLocker unlock")
        secret_bytes = raw_bytes.decode("utf-8").strip().encode("utf-8")
        fd, tmp_key = tempfile.mkstemp(prefix=".aipe-bitlk-", dir=str(keyfile.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(secret_bytes)
            os.chmod(tmp_key, 0o600)
            sudo_cmd(
                ["cryptsetup", "open", "--type", "bitlk", "--readonly", "--key-file", tmp_key, device, mapper],
                timeout=30,
            )
        finally:
            Path(tmp_key).unlink(missing_ok=True)
        fstype = _mount_ro_filesystem(f"/dev/mapper/{mapper}", mount_point)
        print(json.dumps({
            "unlocked": True, "type": "bitlocker", "mapper": f"/dev/mapper/{mapper}",
            "mountPoint": str(mount_point), "fstype": fstype, "readOnly": True,
        }))
        return 0

    raise ValueError(f"Unsupported encryption type: {kind}")


def _expand_block_devices(devices: list[Path]) -> list[str]:
    """Expand disks into unique block paths covering both whole disks and child partitions."""
    expanded: list[str] = []
    seen: set[str] = set()
    for dev in devices:
        if not dev.is_block_device():
            continue
        candidates = [str(dev)]
        if shutil.which("lsblk"):
            res = run_cmd(["lsblk", "-ln", "-o", "PATH", str(dev)], check=False, timeout=5)
            if res.returncode == 0 and res.stdout.strip():
                lsblk_paths = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
                # Unlock whole disk before children so children follow rw propagation cleanly
                candidates = lsblk_paths
        for item in candidates:
            if item not in seen:
                seen.add(item)
                expanded.append(item)
    return expanded


@contextmanager
def transactional_block_rw(devices: list[Path], *, dry_run: bool = False):
    """Temporarily unlock block devices & child partitions for Tier 2 commit and unconditionally restore RO=1."""
    block_devs = _expand_block_devices(devices)
    if block_devs and not dry_run:
        for dev in block_devs:
            mounted = run_cmd(["findmnt", "-nr", "-S", dev], check=False, timeout=5)
            if mounted.returncode == 0 and mounted.stdout.strip():
                raise RuntimeError(f"Refusing commit while target {dev} is mounted: {mounted.stdout.strip()}")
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


def _change_payload_bytes(chg: dict) -> bytes:
    """Resolve UTF-8 text or binary payload bytes for a manifest change entry."""
    import base64

    if "sourcePath" in chg and chg["sourcePath"]:
        return Path(chg["sourcePath"]).read_bytes()
    if "afterBase64" in chg and chg["afterBase64"] is not None:
        return base64.b64decode(chg["afterBase64"], validate=True)
    if "afterContent" in chg and chg["afterContent"] is not None:
        return str(chg["afterContent"]).encode("utf-8")
    raise ValueError("Commit change must provide sourcePath, afterBase64, or afterContent")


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
    for chg in changes:
        if part := chg.get("partition"):
            p = Path(part)
            if p not in devices_to_lock:
                devices_to_lock.append(p)

    with transactional_block_rw(devices_to_lock, dry_run=args.dry_run):
        for idx, chg in enumerate(changes):
            dest_raw = str(chg["destPath"])
            dest = Path(dest_raw)
            if not dest.is_absolute():
                raise ValueError(f"Commit destination must be absolute: {dest}")
            payload_bytes = _change_payload_bytes(chg)
            bkp = backup_dir / f"{idx:02d}-{dest.name}.bak"
            part_dev = chg.get("partition")

            if part_dev:
                part_path = Path(part_dev)
                part_runner = sudo_cmd if part_path.is_block_device() else run_cmd
                env = {"LIBGUESTFS_BACKEND": "direct"}
                part_runner(
                    ["guestfish", "--ro", "--format=raw", "-a", str(part_path), "-m", "/dev/sda:/:ro", "--", "-download", dest_raw, str(bkp)],
                    check=False, timeout=60, env=env,
                )
                if not args.dry_run:
                    with tempfile.TemporaryDirectory(prefix="aipe-commit-") as tmp:
                        stage_file = Path(tmp) / dest.name
                        stage_file.write_bytes(payload_bytes)
                        parent_dir = str(dest.parent)
                        ul = part_runner(
                            [
                                "guestfish", "--rw", "--format=raw", "-a", str(part_path), "-m", "/dev/sda:/:rw", "--",
                                "mkdir-p", parent_dir, ":", "upload", str(stage_file), dest_raw, ":", "sync",
                            ],
                            check=False, timeout=60, env=env,
                        )
                        if ul.returncode != 0:
                            raise RuntimeError(f"Partition commit failed for {part_path}:{dest_raw}: {ul.stderr.strip()}")
                applied.append({"dest": dest_raw, "partition": str(part_path), "backup": str(bkp)})
            else:
                if dest.exists():
                    shutil.copy2(dest, bkp)
                if not args.dry_run:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(payload_bytes)
                applied.append({"dest": str(dest), "partition": None, "backup": str(bkp)})

    rollback = backup_dir / "rollback.sh"
    rb_lines = ["#!/bin/sh", "set -eu"]
    for item in applied:
        if not Path(item["backup"]).exists():
            continue
        if item["partition"]:
            rb_lines.append(
                f'LIBGUESTFS_BACKEND=direct guestfish --rw --format=raw -a "{item["partition"]}" -m /dev/sda:/:rw -- upload "{item["backup"]}" "{item["dest"]}" : sync'
            )
        else:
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
        keep_overlay=args.keep_overlay,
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
    p_wsbx.add_argument("--keep-overlay", action="store_true", help="Keep disposable CoW overlay after boot")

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
