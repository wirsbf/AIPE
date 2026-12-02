#!/usr/bin/env python3
"""Windows offline inspection, anti-false-BSOD CoW QEMU sandbox boot, and repair helpers."""

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

from aipe_rescue import (
    admission_status,
    inspect_os_via_guestfish,
    run_bsod_ocr,
    run_cmd,
    sha256_file,
    stage0_health_check,
    sudo_cmd,
    write_telemetry,
)

OVERLAY_MINIMUM_FREE_MIB = 256
SHA256_GUARD_MAX_BYTES = 256 * 1024 * 1024
BOOT_STORAGE_DRIVERS = ("stornvme", "storahci", "iaStorVD", "iaStorV", "nvme", "pciide")


def _detect_sector_sizes(device: Path) -> tuple[int, int]:
    """Detect logical and physical sector sizes for a block device (handles 4Kn disks)."""
    if not device.is_block_device():
        return (512, 512)
    logical, physical = 512, 512
    proc = sudo_cmd(["blockdev", "--getss", "--getpbsz", str(device)], check=False, timeout=10)
    if proc.returncode == 0:
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().isdigit()]
        if len(lines) >= 1:
            logical = int(lines[0])
        if len(lines) >= 2:
            physical = int(lines[1])
    return (logical if logical in (512, 4096) else 512, physical if physical in (512, 4096) else 512)


def _ensure_block_readonly(device: Path, stage: str) -> int:
    """Verify kernel blockdev READ-ONLY state == 1 before and after sandbox use."""
    proc = sudo_cmd(["blockdev", "--getro", str(device)], check=False, timeout=10)
    if proc.returncode != 0 or proc.stdout.strip() != "1":
        raise RuntimeError(f"Block device {device} is not strictly READ-ONLY ({stage}: ro={proc.stdout.strip()!r})")
    return 1


def _chown_caller(path: Path) -> None:
    """Return ownership of files created under sudo back to the unprivileged Live user."""
    if os.geteuid() == 0 or not path.exists():
        return
    sudo_cmd(["chown", "-R", f"{os.getuid()}:{os.getgid()}", str(path)], check=False, timeout=15)


def select_ovmf_firmware(adm: dict) -> tuple[str | None, str | None, bool]:
    """Select matched OVMF CODE/VARS pair; enable Secure Boot only with enrolled .ms vars."""
    if adm.get("ovmfMsCode") and adm.get("ovmfMsVars"):
        return adm["ovmfMsCode"], adm["ovmfMsVars"], True
    if adm.get("ovmfCode") and adm.get("ovmfVars"):
        return adm["ovmfCode"], adm["ovmfVars"], False
    return (adm.get("ovmfSecbootCode") or adm.get("ovmfCode"), adm.get("ovmfVars"), False)


def _classify_boot_outcome(
    ocr_result: dict,
    *,
    qemu_exit_code: int | None,
    has_screenshot: bool,
    qemu_stderr: str,
) -> str:
    if qemu_exit_code not in (None, 0) and not has_screenshot and not ocr_result.get("stopCodes"):
        return "qemu_error"
    if ocr_result.get("stopCodes"):
        return "bsod"
    if ocr_result.get("bitlockerPromptDetected"):
        return "bitlocker_prompt"
    if ocr_result.get("recoveryDetected"):
        return "winre_recovery"
    if has_screenshot:
        return "boot_progressed"
    if qemu_stderr.strip() and qemu_exit_code not in (None, 0):
        return "qemu_error"
    return "timeout_unknown"


def _terminate_process_group(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        try:
            proc.wait(timeout=3)
        except Exception:
            pass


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


def _find_xml_child(parent, name: str):
    target = name.lower()
    for child in parent.findall("node"):
        if child.attrib.get("name", "").lower() == target:
            return child
    return None


def _read_xml_value(node, key: str) -> str | None:
    target = key.lower()
    for val in node.findall("value"):
        if val.attrib.get("key", "").lower() == target:
            if "value" in val.attrib:
                return val.attrib["value"]
            return (val.text or "").strip()
    return None


def inspect_system_hive(hive_file: Path) -> dict:
    """Parse a Windows SYSTEM hive with hivexml to resolve active ControlSet and service entries."""
    import xml.etree.ElementTree as ET

    if not shutil.which("hivexml"):
        raise RuntimeError("hivexml is not installed (install libhivex-bin)")
    proc = subprocess.run(["hivexml", str(hive_file)], capture_output=True, text=True, check=True, timeout=30)
    root = ET.fromstring(proc.stdout)
    first_node = root.find("node")
    hive_root = first_node if first_node is not None else root

    control_set = "ControlSet001"
    select_node = _find_xml_child(hive_root, "Select")
    if select_node is not None:
        raw_cur = _read_xml_value(select_node, "Current")
        if raw_cur is not None:
            try:
                cur_num = int(raw_cur, 0)
                if 1 <= cur_num <= 999:
                    control_set = f"ControlSet{cur_num:03d}"
            except ValueError:
                pass

    cs_node = _find_xml_child(hive_root, control_set)
    if cs_node is None:
        for child in hive_root.findall("node"):
            cname = child.attrib.get("name", "")
            if cname.lower().startswith("controlset"):
                cs_node = child
                control_set = cname
                break
    else:
        control_set = cs_node.attrib.get("name", control_set)

    services: dict[str, dict] = {}
    services_name = "Services"
    if cs_node is not None:
        svc_root = _find_xml_child(cs_node, "Services")
        if svc_root is not None:
            services_name = svc_root.attrib.get("name", "Services")
            for svc in svc_root.findall("node"):
                name = svc.attrib.get("name", "")
                if not name:
                    continue
                services[name] = {
                    "key": name,
                    "start": _read_xml_value(svc, "Start"),
                    "imagePath": _read_xml_value(svc, "ImagePath") or "",
                    "type": _read_xml_value(svc, "Type"),
                    "hasStartOverride": _find_xml_child(svc, "StartOverride") is not None,
                    "siblingValues": [v.attrib.get("key", "") for v in svc.findall("value") if v.attrib.get("key")],
                }
    return {
        "controlSet": control_set,
        "servicesNodeName": services_name,
        "services": services,
    }


def _resolve_service_key(hive_info: dict, service_or_driver: str) -> tuple[str | None, dict | None]:
    """Resolve a service name or '<driver>.sys' image filename to its actual Services subkey."""
    query = service_or_driver.strip()
    if not query:
        return None, None
    services = hive_info["services"]
    lower_map = {k.lower(): k for k in services}
    stem = query[:-4] if query.lower().endswith(".sys") else query
    for candidate in (query.lower(), stem.lower()):
        if candidate in lower_map:
            key = lower_map[candidate]
            return key, services[key]
    target_sys = f"{stem.lower()}.sys"
    for key, meta in services.items():
        img_base = meta["imagePath"].replace("/", "\\").rsplit("\\", 1)[-1].strip().lower()
        if img_base and img_base in {query.lower(), target_sys}:
            return key, meta
    return None, None


def _apply_hivex_start_value(
    hive_file: Path,
    service_name: str,
    start_value: int,
    *,
    clear_start_override: bool = False,
) -> dict:
    """Update ONLY a Windows service Start DWORD (plus optional StartOverride) preserving sibling keys."""
    if not shutil.which("reged"):
        raise RuntimeError("reged is not installed (install chntpw)")
    hive_info = inspect_system_hive(hive_file)
    resolved_key, meta = _resolve_service_key(hive_info, service_name)
    if not resolved_key or meta is None:
        raise RuntimeError(f"Service key not found in SYSTEM hive ({hive_info['controlSet']}): {service_name}")

    cs_name = hive_info["controlSet"]
    svc_node = hive_info["servicesNodeName"]
    reg_lines = [
        "Windows Registry Editor Version 5.00",
        "",
        f"[HKEY_LOCAL_MACHINE\\SYSTEM\\{cs_name}\\{svc_node}\\{resolved_key}]",
        f'"Start"=dword:{start_value:08x}',
    ]
    if clear_start_override and meta["hasStartOverride"]:
        reg_lines.extend([
            "",
            f"[HKEY_LOCAL_MACHINE\\SYSTEM\\{cs_name}\\{svc_node}\\{resolved_key}\\StartOverride]",
            '"0"=dword:00000000',
        ])
    reg_payload = "\r\n".join(reg_lines) + "\r\n"

    fd, tmp_reg = tempfile.mkstemp(prefix="aipe-reg-", suffix=".reg", dir=str(hive_file.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(reg_payload)
        proc = subprocess.run(
            ["reged", "-C", "-I", str(hive_file), "HKEY_LOCAL_MACHINE\\SYSTEM", tmp_reg],
            capture_output=True,
            text=True,
            timeout=20,
        )
        # chntpw reged exits with 2 when hives are modified & committed, 0 when unchanged
        if proc.returncode not in (0, 2):
            raise RuntimeError(f"reged failed (rc={proc.returncode}): {proc.stdout} {proc.stderr}".strip())
    finally:
        Path(tmp_reg).unlink(missing_ok=True)

    # Verify Start changed and sibling values (e.g. ImagePath, Type) were NOT wiped.
    after_info = inspect_system_hive(hive_file)
    after_meta = after_info["services"].get(resolved_key)
    if not after_meta:
        raise RuntimeError(f"Service key disappeared after reged update: {resolved_key}")
    try:
        observed_start = int(after_meta["start"], 0) if after_meta["start"] is not None else None
    except ValueError:
        observed_start = None
    if observed_start != start_value:
        raise RuntimeError(f"Service {resolved_key} Start expected {start_value}, got {after_meta['start']}")
    if meta["imagePath"] and not after_meta["imagePath"]:
        raise RuntimeError(f"Service {resolved_key} lost ImagePath during hive edit")
    return {
        "controlSet": cs_name,
        "serviceKey": resolved_key,
        "previousStart": meta["start"],
        "newStart": start_value,
        "imagePathPreserved": after_meta["imagePath"] == meta["imagePath"],
        "clearedStartOverride": bool(clear_start_override and meta["hasStartOverride"]),
    }


def _mount_overlay_rw_args(gf_runner, overlay: Path, part_dev: str, gf_cmds: list[str]) -> tuple[subprocess.CompletedProcess, bool]:
    """Run guestfish --rw on an overlay partition, clearing dirty/hiberfil ONLY on the overlay if needed."""
    env = {"LIBGUESTFS_BACKEND": "direct"}
    base_cmd = ["guestfish", "--rw", "--format=qcow2", "-a", str(overlay)]
    proc = gf_runner([*base_cmd, "-m", f"{part_dev}:/:rw", "--", *gf_cmds], check=False, timeout=90, env=env)
    if proc.returncode == 0:
        return proc, False
    # Retry ONLY on disposable CoW overlay: clear dirty flag and strip hiberfil.sys via ntfs-3g remove_hiberfile
    retry = gf_runner(
        [
            *base_cmd, "--", "run", ":",
            "-ntfsfix", part_dev, "clearbadsectors:false", ":",
            "mount-options", "rw,remove_hiberfile", part_dev, "/", ":",
            *gf_cmds,
        ],
        check=False, timeout=90, env=env,
    )
    return retry, (retry.returncode == 0)


def apply_windows_overlay_patch(
    overlay: Path,
    efi_dev: str | None,
    sys_dev: str | None,
    strategy: str,
    *,
    driver_name: str | None = None,
    privileged: bool = False,
    bootmgfw_path: str = "/EFI/Microsoft/Boot/bootmgfw.efi",
    system_hive_path: str = "/Windows/System32/config/SYSTEM",
) -> dict:
    """Apply an offline Windows EFI or registry repair inside a disposable CoW overlay."""
    gf_runner = sudo_cmd if privileged else run_cmd
    env = {"LIBGUESTFS_BACKEND": "direct"}
    with tempfile.TemporaryDirectory(prefix="aipe-win-patch-") as tmp:
        tmp_path = Path(tmp)
        if strategy == "restore-efi-fallback":
            if not efi_dev:
                raise ValueError("No Windows EFI partition detected")
            bootmgfw = tmp_path / "bootmgfw.efi"
            proc = gf_runner(
                [
                    "guestfish", "--rw", "--format=qcow2", "-a", str(overlay), "-m", f"{efi_dev}:/:rw", "--",
                    "download", bootmgfw_path, str(bootmgfw), ":",
                    "mkdir-p", "/EFI/BOOT", ":",
                    "upload", str(bootmgfw), "/EFI/BOOT/BOOTX64.EFI", ":", "sync",
                ],
                check=False,
                timeout=90,
                env=env,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"Failed restoring EFI fallback on overlay: {proc.stderr.strip()}")
            return {"strategy": strategy, "efiPartition": efi_dev, "temporaryOverlayOnly": False}

        if strategy in ("enable-storage-drivers", "disable-problem-driver"):
            if not sys_dev:
                raise ValueError("No Windows system partition detected")
            hive = tmp_path / "SYSTEM"
            dl_proc = gf_runner(
                [
                    "guestfish", "--ro", "--format=qcow2", "-a", str(overlay), "-m", f"{sys_dev}:/:ro", "--",
                    "download", system_hive_path, str(hive),
                ],
                check=False,
                timeout=90,
                env=env,
            )
            if dl_proc.returncode != 0:
                raise RuntimeError(f"Failed downloading SYSTEM hive from overlay: {dl_proc.stderr.strip()}")
            if privileged:
                _chown_caller(hive)

            if strategy == "enable-storage-drivers":
                hive_info = inspect_system_hive(hive)
                updated_services = []
                for svc in BOOT_STORAGE_DRIVERS:
                    resolved, _ = _resolve_service_key(hive_info, svc)
                    if resolved:
                        res = _apply_hivex_start_value(hive, resolved, 0, clear_start_override=True)
                        updated_services.append(res["serviceKey"])
                if not updated_services:
                    raise RuntimeError("No standard Windows boot storage driver keys found in SYSTEM hive")
                note = {"services": updated_services, "start": 0, "temporaryOverlayOnly": True}
            else:
                if not driver_name or not driver_name.replace(".", "").replace("_", "").replace("-", "").isalnum():
                    raise ValueError("A valid Windows service/driver name is required")
                res = _apply_hivex_start_value(hive, driver_name, 4)
                note = {
                    "service": res["serviceKey"],
                    "controlSet": res["controlSet"],
                    "start": 4,
                    "temporaryOverlayOnly": False,
                }

            ul_proc, cleared_dirty = _mount_overlay_rw_args(
                gf_runner,
                overlay,
                sys_dev,
                ["upload", str(hive), system_hive_path, ":", "sync"],
            )
            if ul_proc.returncode != 0:
                raise RuntimeError(f"Failed writing patched SYSTEM hive back to overlay: {ul_proc.stderr.strip()}")
            return {"strategy": strategy, "systemPartition": sys_dev, "clearedOverlayDirty": cleared_dirty, **note}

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
    keep_overlay: bool = False,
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
            "bootStatus": "admission_denied",
            "reason": "Host lacks KVM or minimum available RAM for Windows QEMU sandbox",
            "admission": adm,
        }
    guest_ram_mib = int(adm.get("windowsGuestRamMib") or 4096)

    output_dir.mkdir(parents=True, exist_ok=True)
    free_mib = shutil.disk_usage(output_dir).free // (1024 * 1024)
    if free_mib < OVERLAY_MINIMUM_FREE_MIB:
        raise RuntimeError(
            f"Insufficient free space at {output_dir} ({free_mib} MiB < {OVERLAY_MINIMUM_FREE_MIB} MiB); "
            "pick a writableDestination with more space"
        )

    is_blk = base.is_block_device()
    runner = sudo_cmd if (is_blk and os.geteuid() != 0) else run_cmd
    privileged = bool(is_blk and os.geteuid() != 0)

    base_hash = None
    base_guard = None
    if is_blk:
        _ensure_block_readonly(base, "pre_sandbox")
    elif base.is_file():
        st = base.stat()
        if st.st_size <= SHA256_GUARD_MAX_BYTES:
            base_hash = sha256_file(base)
        else:
            base_guard = (st.st_size, st.st_mtime_ns, st.st_ino)

    overlay = output_dir / "windows-overlay.qcow2"
    if is_blk:
        fmt = "raw"
    else:
        info_out = run_cmd(["qemu-img", "info", "--output=json", str(base)], timeout=15).stdout
        fmt = json.loads(info_out).get("format", "qcow2")

    runner(["qemu-img", "create", "-q", "-f", "qcow2", "-F", fmt, "-b", str(base), str(overlay)], timeout=20)
    if privileged:
        _chown_caller(overlay)

    probe = inspect_os_via_guestfish(base) if ((base.is_file() or is_blk) and shutil.which("guestfish")) else {}
    win = probe.get("windows", {})
    efi_dev = win.get("efiPartition")
    sys_dev = win.get("systemPartition")
    bootmgfw_path = win.get("bootmgfwPath") or "/EFI/Microsoft/Boot/bootmgfw.efi"
    hive_path = win.get("systemHivePath") or "/Windows/System32/config/SYSTEM"
    boot_mode = win.get("bootMode") or ("uefi" if efi_dev else "bios")

    patches = []
    if sys_dev and apply_anti_bsod and shutil.which("reged") and shutil.which("hivexml"):
        patches.append(
            apply_windows_overlay_patch(
                overlay, efi_dev, sys_dev, "enable-storage-drivers",
                privileged=privileged, system_hive_path=hive_path,
            )
        )
    if apply_anti_bsod and efi_dev and not win.get("hasFallbackBootx64"):
        patches.append(
            apply_windows_overlay_patch(
                overlay, efi_dev, sys_dev, "restore-efi-fallback",
                privileged=privileged, bootmgfw_path=bootmgfw_path,
            )
        )
    if strategy:
        patches.append(
            apply_windows_overlay_patch(
                overlay, efi_dev, sys_dev, strategy,
                driver_name=driver_name, privileged=privileged,
                bootmgfw_path=bootmgfw_path, system_hive_path=hive_path,
            )
        )

    code, vars_src, secboot_on = select_ovmf_firmware(adm)
    vars_file = output_dir / "win.vars.fd"
    if vars_src and boot_mode == "uefi":
        shutil.copyfile(vars_src, vars_file)

    qmp_sock = output_dir / "qmp.sock"
    tpm_dir = output_dir / "tpm"
    tpm_sock = tpm_dir / "swtpm.sock"
    tpm_log = output_dir / "swtpm.stderr.log"
    qemu_log = output_dir / "qemu.stderr.log"
    tpm_proc = None
    tpm_fh = None
    qemu_fh = None
    vm = None

    try:
        if adm["swtpmAvailable"] and boot_mode == "uefi":
            tpm_dir.mkdir(exist_ok=True)
            tpm_cmd = [
                "swtpm", "socket", "--tpmstate", f"dir={tpm_dir}",
                "--ctrl", f"type=unixio,path={tpm_sock}", "--tpm2", "--flags", "not-need-init",
            ]
            if privileged:
                tpm_cmd = ["sudo", "-n", *tpm_cmd]
            tpm_fh = tpm_log.open("w", encoding="utf-8")
            tpm_proc = subprocess.Popen(
                tpm_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=tpm_fh, start_new_session=True,
            )
            tpm_deadline = time.monotonic() + 5.0
            while time.monotonic() < tpm_deadline:
                if tpm_sock.exists():
                    break
                if tpm_proc.poll() is not None:
                    raise RuntimeError(f"swtpm exited early ({tpm_proc.returncode}): {tpm_log.read_text(errors='replace')[-400:]}")
                time.sleep(0.1)
            if not tpm_sock.exists():
                raise RuntimeError(f"swtpm socket did not appear at {tpm_sock}")

        logical_bs, physical_bs = _detect_sector_sizes(base) if is_blk else (512, 512)
        block_props = f",logical_block_size={logical_bs},physical_block_size={physical_bs}" if logical_bs == 4096 else ""
        drive_dev = (
            f"nvme,drive=winboot,serial=aipe_win_nvme{block_props}"
            if disk_bus == "nvme"
            else f"ide-hd,drive=winboot,bus=ide.0{block_props}"
        )

        cmd = [
            "qemu-system-x86_64",
            "-machine", "q35,accel=kvm,smm=on" if boot_mode == "uefi" else "q35,accel=kvm",
            "-cpu", "host,hv_relaxed,hv_spinlocks=0x1fff,hv_vapic,hv_time",
            "-m", str(guest_ram_mib), "-smp", "4",
            "-display", "none", "-vga", "none", "-device", "VGA,vgamem_mb=64",
            "-net", "none", "-no-reboot",
            "-drive", f"file={overlay},if=none,id=winboot,format=qcow2,cache=unsafe",
            "-device", drive_dev,
            "-qmp", f"unix:{qmp_sock},server=on,wait=off",
        ]
        if boot_mode == "uefi" and code and vars_src:
            if secboot_on:
                cmd.extend(["-global", "driver=cfi.pflash01,property=secure,value=on"])
            cmd.extend([
                "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
                "-drive", f"if=pflash,format=raw,file={vars_file}",
            ])
        if tpm_proc:
            cmd.extend([
                "-chardev", f"socket,id=chrtpm,path={tpm_sock}",
                "-tpmdev", "emulator,id=tpm0,chardev=chrtpm",
                "-device", "tpm-tis,tpmdev=tpm0",
            ])
        if privileged:
            cmd = ["sudo", "-n", *cmd]

        write_telemetry(job_id, "windows_sandbox", "qemu_boot", str(base), progress=50, detail=f"Booting Windows overlay ({disk_bus}, {boot_mode})")
        ocr_result = {"stopCodes": [], "failingDrivers": [], "text": "", "recoveryDetected": False, "bitlockerPromptDetected": False}
        ppm_path = output_dir / "screen.ppm"
        best_ppm = output_dir / "screen-diagnostic.ppm"
        qemu_fh = qemu_log.open("w", encoding="utf-8")
        vm = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=qemu_fh, start_new_session=True)

        # Wait briefly for QMP socket so periodic polling catches early BSODs before AutoReboot
        qmp_deadline = time.monotonic() + min(15.0, max(5.0, float(wait_seconds)))
        while time.monotonic() < qmp_deadline and vm.poll() is None:
            if qmp_sock.exists():
                if privileged:
                    sudo_cmd(["chmod", "0666", str(qmp_sock)], check=False, timeout=5)
                break
            time.sleep(0.25)

        boot_deadline = time.monotonic() + max(5, wait_seconds)
        next_poll = time.monotonic() + 2.0
        while time.monotonic() < boot_deadline and vm.poll() is None:
            now = time.monotonic()
            if qmp_sock.exists() and now >= next_poll:
                try:
                    qmp_screendump(qmp_sock, ppm_path)
                    if ppm_path.is_file() and adm["tesseractAvailable"]:
                        cur_ocr = run_bsod_ocr(ppm_path)
                        ocr_result = cur_ocr
                        if cur_ocr.get("stopCodes") or cur_ocr.get("recoveryDetected") or cur_ocr.get("bitlockerPromptDetected"):
                            shutil.copyfile(ppm_path, best_ppm)
                            break
                except Exception:
                    pass
                next_poll = now + 3.0
            time.sleep(0.5)

        # Final screendump if we never captured a high-signal diagnostic screen and QMP is still alive
        if not best_ppm.is_file() and qmp_sock.exists() and vm.poll() is None:
            try:
                qmp_screendump(qmp_sock, ppm_path)
                if ppm_path.is_file() and adm["tesseractAvailable"]:
                    ocr_result = run_bsod_ocr(ppm_path)
            except Exception:
                pass

        if best_ppm.is_file():
            shutil.copyfile(best_ppm, ppm_path)
            best_ppm.unlink(missing_ok=True)
    finally:
        exit_code = vm.poll() if vm is not None else None
        _terminate_process_group(vm)
        _terminate_process_group(tpm_proc)
        if qemu_fh is not None:
            qemu_fh.close()
        if tpm_fh is not None:
            tpm_fh.close()
        if privileged:
            _chown_caller(output_dir)
        if not keep_overlay:
            overlay.unlink(missing_ok=True)
            vars_file.unlink(missing_ok=True)
            qmp_sock.unlink(missing_ok=True)
            shutil.rmtree(tpm_dir, ignore_errors=True)

    base_guard_status: dict = {"mode": "none"}
    if is_blk:
        ro_val = _ensure_block_readonly(base, "post_sandbox")
        base_guard_status = {"mode": "blockdev_ro", "readOnly": ro_val}
    elif base_hash is not None:
        after_hash = sha256_file(base)
        if after_hash != base_hash:
            raise RuntimeError("Windows base image checksum changed unexpectedly")
        base_guard_status = {"mode": "sha256", "baseSha256": after_hash}
    elif base_guard is not None:
        st_after = base.stat()
        if (st_after.st_size, st_after.st_mtime_ns, st_after.st_ino) != base_guard:
            raise RuntimeError("Windows base image metadata changed unexpectedly")
        base_guard_status = {"mode": "stat_guard", "size": st_after.st_size}
    else:
        base_guard_status = {"mode": "none"}

    qemu_stderr = qemu_log.read_text(errors="replace") if qemu_log.is_file() else ""
    boot_status = _classify_boot_outcome(
        ocr_result,
        qemu_exit_code=exit_code,
        has_screenshot=ppm_path.is_file(),
        qemu_stderr=qemu_stderr,
    )

    write_telemetry(job_id, "windows_sandbox", "completed", str(base), progress=100, detail=f"Windows sandbox finished ({boot_status})")
    return {
        "jobId": job_id,
        "sandboxMode": "qemu_cow",
        "bootMode": boot_mode,
        "bootStatus": boot_status,
        "guestRamMib": guest_ram_mib,
        "secureBootEnabled": secboot_on,
        "overlay": str(overlay) if overlay.exists() else None,
        "screenPath": str(ppm_path) if ppm_path.is_file() else None,
        "qemuStderrPath": str(qemu_log) if qemu_log.is_file() else None,
        "qemuExitCode": exit_code,
        "patchesApplied": patches,
        "ocr": ocr_result,
        "baseSha256": base_guard_status.get("baseSha256"),
        "baseIntegrity": base_guard_status,
    }
