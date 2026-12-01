#!/usr/bin/env python3
"""Windows offline inspection, anti-false-BSOD CoW QEMU sandbox boot, and repair helpers."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import uuid

from aipe_rescue import (
    admission_status,
    inspect_os_via_guestfish,
    parse_bsod_ocr,
    run_cmd,
    sha256_file,
    stage0_health_check,
    sudo_cmd,
    write_telemetry,
)


def qmp_screendump(qmp_sock: Path, output_ppm: Path) -> None:
    """Capture a single framebuffer screenshot from a running QEMU instance over QMP."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(str(qmp_sock))
        with sock.makefile("rwb") as wire:
            json.loads(wire.readline())

            def call(cmd: str, **args) -> dict:
                wire.write((json.dumps({"execute": cmd, "arguments": args}) + "\n").encode("utf-8"))
                wire.flush()
                for line in wire:
                    msg = json.loads(line)
                    if "error" in msg:
                        raise RuntimeError(msg["error"])
                    if "return" in msg:
                        return msg["return"]
                raise RuntimeError("QMP disconnected")

            call("qmp_capabilities")
            call("screendump", filename=str(output_ppm))


def _apply_hivex_start_value(hive_file: Path, service_name: str, start_value: int) -> None:
    """Update a Windows driver service Start DWORD inside a SYSTEM hive using hivexsh."""
    if not shutil.which("hivexsh"):
        raise RuntimeError("hivexsh is not installed (install libhivex-bin)")
    script = (
        f"cd ControlSet001\\Services\\{service_name}\n"
        f"setval 1\n"
        f"Start\n"
        f"dword:{start_value:08x}\n"
        f"commit\n"
    )
    subprocess.run(
        ["hivexsh", "-w", str(hive_file)],
        input=script,
        text=True,
        check=True,
        timeout=20,
    )


def apply_windows_overlay_patch(
    overlay: Path,
    efi_dev: str | None,
    sys_dev: str | None,
    strategy: str,
    *,
    driver_name: str | None = None,
) -> dict:
    """Apply an offline Windows EFI or registry repair inside a disposable CoW overlay."""
    with tempfile.TemporaryDirectory(prefix="aipe-win-patch-") as tmp:
        tmp_path = Path(tmp)
        if strategy == "restore-efi-fallback":
            if not efi_dev:
                raise ValueError("No Windows EFI partition detected")
            bootmgfw = tmp_path / "bootmgfw.efi"
            run_cmd(
                [
                    "guestfish", "--rw", "--format=qcow2", "-a", str(overlay), "-m", f"{efi_dev}:/:rw", "--",
                    "download", "/EFI/Microsoft/Boot/bootmgfw.efi", str(bootmgfw), ":",
                    "mkdir-p", "/EFI/BOOT", ":",
                    "upload", str(bootmgfw), "/EFI/BOOT/BOOTX64.EFI", ":", "sync",
                ],
                timeout=60,
                env={"LIBGUESTFS_BACKEND": "direct"},
            )
            return {"strategy": strategy, "efiPartition": efi_dev, "temporaryOverlayOnly": False}

        if strategy in ("enable-storage-drivers", "disable-problem-driver"):
            if not sys_dev:
                raise ValueError("No Windows system partition detected")
            hive = tmp_path / "SYSTEM"
            run_cmd(
                [
                    "guestfish", "--ro", "--format=qcow2", "-a", str(overlay), "-m", f"{sys_dev}:/:ro", "--",
                    "download", "/Windows/System32/config/SYSTEM", str(hive),
                ],
                timeout=60,
                env={"LIBGUESTFS_BACKEND": "direct"},
            )
            if strategy == "enable-storage-drivers":
                for svc in ("stornvme", "storahci"):
                    _apply_hivex_start_value(hive, svc, 0)
                note = {"services": ["stornvme", "storahci"], "start": 0, "temporaryOverlayOnly": True}
            else:
                if not driver_name or not driver_name.replace("_", "").replace("-", "").isalnum():
                    raise ValueError("A valid Windows service/driver name is required")
                _apply_hivex_start_value(hive, driver_name, 4)
                note = {"service": driver_name, "start": 4, "temporaryOverlayOnly": False}

            run_cmd(
                [
                    "guestfish", "--rw", "--format=qcow2", "-a", str(overlay), "-m", f"{sys_dev}:/:rw", "--",
                    "upload", str(hive), "/Windows/System32/config/SYSTEM", ":", "sync",
                ],
                timeout=60,
                env={"LIBGUESTFS_BACKEND": "direct"},
            )
            return {"strategy": strategy, "systemPartition": sys_dev, **note}

    raise ValueError(f"Unsupported Windows repair strategy: {strategy}")


def run_windows_sandbox_boot(
    base: Path,
    output_dir: Path,
    *,
    disk_bus: str = "nvme",
    wait_seconds: int = 25,
    apply_anti_bsod: bool = True,
    strategy: str | None = None,
    driver_name: str | None = None,
) -> dict:
    """Boot a Windows qcow2/raw disk in a disposable CoW QEMU sandbox with optional OCR check."""
    job_id = f"win-sbx-{uuid.uuid4().hex[:8]}"
    s0 = stage0_health_check([str(base)])
    if s0["circuitBreaker"] == "TRIPPED":
        raise RuntimeError("Stage 0 circuit breaker tripped; aborting Windows sandbox")

    adm = admission_status()
    if not adm["windowsSandboxEligible"]:
        return {
            "jobId": job_id,
            "sandboxMode": "static_only",
            "reason": "Host lacks KVM or >=3072 MiB free RAM for Windows QEMU sandbox",
            "admission": adm,
        }
    guest_ram_mib = int(adm.get("windowsGuestRamMib") or 4096)

    output_dir.mkdir(parents=True, exist_ok=True)
    base_hash = sha256_file(base) if base.is_file() else None
    overlay = output_dir / "windows-overlay.qcow2"
    is_blk = base.is_block_device()
    runner = sudo_cmd if is_blk else run_cmd
    fmt = "raw" if is_blk else json.loads(
        run_cmd(["qemu-img", "info", "--output=json", str(base)], timeout=15).stdout
    ).get("format", "qcow2")
    runner(["qemu-img", "create", "-q", "-f", "qcow2", "-F", fmt, "-b", str(base), str(overlay)], timeout=15)

    patches = []
    if (base.is_file() or is_blk) and shutil.which("guestfish"):
        probe = inspect_os_via_guestfish(base)
        win = probe.get("windows", {})
        efi_dev = win.get("efiPartition")
        sys_dev = win.get("systemPartition")
        if apply_anti_bsod and shutil.which("hivexsh") and sys_dev:
            patches.append(apply_windows_overlay_patch(overlay, efi_dev, sys_dev, "enable-storage-drivers"))
        if apply_anti_bsod and efi_dev and not win.get("hasFallbackBootx64"):
            patches.append(apply_windows_overlay_patch(overlay, efi_dev, sys_dev, "restore-efi-fallback"))
        if strategy:
            patches.append(apply_windows_overlay_patch(overlay, efi_dev, sys_dev, strategy, driver_name=driver_name))

    code = adm["ovmfSecbootCode"] or adm["ovmfCode"]
    vars_file = output_dir / "win.vars.fd"
    shutil.copyfile(adm["ovmfVars"], vars_file)
    qmp_sock = output_dir / "qmp.sock"
    tpm_dir = output_dir / "tpm"
    tpm_sock = tpm_dir / "swtpm.sock"
    tpm_proc = None
    if adm["swtpmAvailable"]:
        tpm_dir.mkdir(exist_ok=True)
        tpm_proc = subprocess.Popen(
            ["swtpm", "socket", "--tpmstate", f"dir={tpm_dir}", "--ctrl", f"type=unixio,path={tpm_sock}", "--tpm2"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time.sleep(0.4)

    drive_dev = "nvme,drive=winboot,serial=aipe_win_nvme" if disk_bus == "nvme" else "ide-hd,drive=winboot,bus=ide.0"
    cmd = [
        "qemu-system-x86_64",
        "-machine", "q35,accel=kvm,smm=on",
        "-cpu", "host,hv_relaxed,hv_spinlocks=0x1fff,hv_vapic,hv_time",
        "-m", str(guest_ram_mib), "-smp", "4",
        "-display", "none", "-vga", "none", "-device", "VGA,vgamem_mb=64",
        "-net", "none", "-no-reboot",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
        "-drive", f"if=pflash,format=raw,file={vars_file}",
        "-drive", f"file={overlay},if=none,id=winboot,format=qcow2,cache=unsafe",
        "-device", drive_dev,
        "-qmp", f"unix:{qmp_sock},server=on,wait=off",
    ]
    if tpm_proc:
        cmd.extend(["-chardev", f"socket,id=chrtpm,path={tpm_sock}", "-tpmdev", "emulator,id=tpm0,chardev=chrtpm", "-device", "tpm-tis,tpmdev=tpm0"])

    write_telemetry(job_id, "windows_sandbox", "qemu_boot", str(base), progress=50, detail=f"Booting Windows overlay ({disk_bus})")
    ocr_result = {"stopCodes": [], "failingDrivers": [], "rawText": ""}
    ppm_path = output_dir / "screen.ppm"
    vm = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + max(5, wait_seconds)
        while time.monotonic() < deadline and vm.poll() is None:
            time.sleep(1)
        if qmp_sock.exists():
            qmp_screendump(qmp_sock, ppm_path)
            if ppm_path.is_file() and adm["tesseractAvailable"]:
                ocr_raw = run_cmd(["tesseract", str(ppm_path), "stdout", "--psm", "6"], check=False, timeout=20).stdout
                ocr_result = parse_bsod_ocr(ocr_raw)
    finally:
        if vm.poll() is None:
            vm.terminate()
            try:
                vm.wait(timeout=5)
            except subprocess.TimeoutExpired:
                vm.kill()
        if tpm_proc and tpm_proc.poll() is None:
            tpm_proc.terminate()
            tpm_proc.wait(timeout=5)

    after_hash = sha256_file(base) if base_hash else None
    if base_hash and after_hash != base_hash:
        raise RuntimeError("Windows base image checksum changed unexpectedly")

    write_telemetry(job_id, "windows_sandbox", "completed", str(base), progress=100, detail="Windows sandbox observation finished")
    return {
        "jobId": job_id,
        "sandboxMode": "qemu_cow",
        "guestRamMib": guest_ram_mib,
        "overlay": str(overlay),
        "screenPath": str(ppm_path) if ppm_path.is_file() else None,
        "patchesApplied": patches,
        "ocr": ocr_result,
        "baseSha256": after_hash,
    }
