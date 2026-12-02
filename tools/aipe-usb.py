#!/usr/bin/env python3
"""Dual-partition AIPE USB installer and decoupled base-ISO / external-apps upgrader.

Partition layout on target USB drive:
  p1: ISO9660 read-only OS base (AIPE_LINUX_MVP)
  p2: UEFI EFI System Partition
  [unallocated reserve gap up to --reserve-mib (default 3072 MiB) for future ISO growth]
  p3: ext4 persistence & external writable apps partition (LABEL=persistence, PARTLABEL=AIPE_PERSIST)
"""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

DEFAULT_RESERVE_MIB = 3072
LINUX_FS_GUID = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"
SYSTEM_PROTECTED_MOUNTS = {"/", "/boot", "/boot/efi", "/efi", "/home", "/usr", "/var"}
PERSISTENCE_CONF_TEXT = (
    "# AIPE selective persistence: keep base OS (/usr, /lib, /etc/udev, kernel) clean for base-ISO upgrades\n"
    "/home union\n"
    "/opt union\n"
    "/etc/NetworkManager/system-connections union\n"
)


def run_cmd(args: list[str], *, input_text: str | None = None, check: bool = True, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(a) for a in args],
        input=input_text,
        text=True,
        capture_output=True,
        check=check,
        timeout=timeout,
    )


def _require_root(allow_image_file: bool = False) -> None:
    if not allow_image_file and os.geteuid() != 0:
        raise PermissionError("Root privileges required to write USB devices (use sudo or pkexec)")


def _partition_path(device: Path, part_num: int) -> Path:
    name = device.name
    sep = "p" if name and name[-1].isdigit() else ""
    return device.with_name(f"{name}{sep}{part_num}")


def _inspect_usb_candidates() -> list[dict]:
    res = run_cmd(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TRAN,RM,HOTPLUG,TYPE,FSTYPE,LABEL,MODEL,MOUNTPOINTS"])
    data = json.loads(res.stdout)
    out = []
    for dev in data.get("blockdevices", []):
        if dev.get("type") != "disk":
            continue
        is_usb = dev.get("tran") == "usb" and bool(dev.get("rm"))
        if is_usb:
            out.append(dev)
    return out


def _verify_target_device(device: Path, *, allow_file_image: bool = False) -> dict:
    if allow_file_image and device.is_file():
        return {"path": str(device), "size": device.stat().st_size, "isFile": True}
    if not device.is_block_device():
        raise ValueError(f"Target is not a block device: {device}")

    res = run_cmd(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TRAN,RM,TYPE,MODEL,MOUNTPOINTS", str(device)])
    devs = json.loads(res.stdout).get("blockdevices", [])
    if not devs:
        raise ValueError(f"lsblk returned no info for {device}")
    disk = devs[0]
    if disk.get("type") != "disk":
        raise ValueError(f"Target must be a whole disk, not partition/device type {disk.get('type')}: {device}")
    if disk.get("tran") != "usb" or not bool(disk.get("rm")):
        raise PermissionError(
            f"Refusing non-USB or non-removable disk {device} (tran={disk.get('tran')}, rm={disk.get('rm')})"
        )

    def _collect_mounts(node: dict) -> list[str]:
        mps = [m for m in (node.get("mountpoints") or []) if m]
        for ch in node.get("children") or []:
            mps.extend(_collect_mounts(ch))
        return mps

    mounts = _collect_mounts(disk)
    bad_mounts = [m for m in mounts if m in SYSTEM_PROTECTED_MOUNTS]
    if bad_mounts:
        raise PermissionError(f"Refusing disk {device} hosting critical system mounts: {bad_mounts}")
    return {"path": str(device), "size": int(disk.get("size") or 0), "model": disk.get("model") or "", "isFile": False}


def _unmount_children(device: Path) -> None:
    if not device.is_block_device():
        return
    res = run_cmd(["lsblk", "-ln", "-o", "PATH,MOUNTPOINT", str(device)], check=False, timeout=10)
    for line in res.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1].strip():
            part_path = parts[0].strip()
            um = run_cmd(["umount", part_path], check=False, timeout=30)
            if um.returncode != 0:
                raise RuntimeError(f"Failed to unmount {part_path}: {um.stderr.strip()}")


def _reread_partitions(device: Path) -> None:
    if not device.is_block_device():
        return
    run_cmd(["sync"], check=False, timeout=30)
    if shutil.which("partprobe"):
        run_cmd(["partprobe", str(device)], check=False, timeout=20)
    else:
        run_cmd(["blockdev", "--rereadpt", str(device)], check=False, timeout=20)
    if shutil.which("udevadm"):
        run_cmd(["udevadm", "settle"], check=False, timeout=15)


def compute_p3_start_sector(iso_bytes: int, disk_bytes: int, sector_size: int = 512, reserve_mib: int = DEFAULT_RESERVE_MIB) -> int:
    """Compute aligned start sector for Partition 3 leaving base-ISO headroom."""
    min_after_iso = ((iso_bytes + 64 * 1024 * 1024) // (1024 * 1024))
    min_after_iso = ((min_after_iso + 63) // 64) * 64
    effective_mib = max(reserve_mib, min_after_iso)
    # Automatically shrink reserve headroom on very small 4-8 GiB flash drives so >= 512 MiB stays free for p3
    max_for_p3_mib = (disk_bytes // (1024 * 1024)) - 512
    if effective_mib > max_for_p3_mib:
        if min_after_iso > max_for_p3_mib:
            raise ValueError(
                f"Disk too small ({disk_bytes // (1024 * 1024)} MiB) for ISO ({iso_bytes // (1024 * 1024)} MiB) + >=512 MiB persistence"
            )
        effective_mib = min_after_iso
    return (effective_mib * 1024 * 1024) // sector_size


def build_sfdisk_append_p3_script(base_dump: str, device: Path, p3_start_sector: int, p3_extra: str = "") -> str:
    """Drop stale last-lba so sfdisk relocates backup GPT and appends Partition 3 cleanly."""
    lines = [ln for ln in base_dump.splitlines() if not ln.startswith("last-lba:")]
    p3_dev = _partition_path(device, 3)
    attrs = f"start={p3_start_sector}"
    if p3_extra:
        attrs = f"{attrs}, {p3_extra}"
    lines.append(f'{p3_dev} : {attrs}, type={LINUX_FS_GUID}, name="AIPE_PERSIST"')
    return "\n".join(lines) + "\n"


def _sha256_file(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def detect_live_boot_usb() -> dict | None:
    """Detect whether we are currently running from an AIPE dual-partition Live USB."""
    if not shutil.which("findmnt"):
        return None
    src = run_cmd(["findmnt", "-nr", "-o", "SOURCE", "/run/live/medium"], check=False, timeout=5)
    if src.returncode != 0 or not src.stdout.strip():
        return None
    medium_part = Path(src.stdout.strip().splitlines()[0])
    if not medium_part.is_block_device():
        return None
    pk = run_cmd(["lsblk", "-no", "PKNAME", str(medium_part)], check=False, timeout=5)
    disk_name = pk.stdout.strip().splitlines()[0] if pk.returncode == 0 and pk.stdout.strip() else ""
    disk_dev = Path(f"/dev/{disk_name}") if disk_name else medium_part
    p3_part = None
    ls_res = run_cmd(["lsblk", "-ln", "-o", "PATH,LABEL,PARTLABEL", str(disk_dev)], check=False, timeout=5)
    for ln in ls_res.stdout.splitlines():
        cols = ln.split()
        if cols and cols[0] != str(disk_dev) and ("persistence" in cols[1:] or "AIPE_PERSIST" in cols[1:]):
            p3_part = Path(cols[0])
            break
    cmdline = Path("/proc/cmdline").read_text(errors="replace") if Path("/proc/cmdline").is_file() else ""
    return {
        "disk": str(disk_dev),
        "mediumPart": str(medium_part),
        "persistPart": str(p3_part) if p3_part else None,
        "dualPartition": p3_part is not None,
        "persistenceActive": Path("/mnt/aipe-usb").is_dir() and bool(re.search(r"\bpersistence\b", cmdline)),
    }


def merge_base_iso_with_p3(iso_dump: str, iso_dev: Path, target_dev: Path, p3_dump_line: str) -> str:
    """Rewrite GPT script combining new base ISO p1/p2 with preserved Partition 3 entry."""
    iso_p1 = re.escape(str(_partition_path(iso_dev, 1)))
    iso_p2 = re.escape(str(_partition_path(iso_dev, 2)))
    tgt_p1 = str(_partition_path(target_dev, 1))
    tgt_p2 = str(_partition_path(target_dev, 2))
    tgt_p3 = str(_partition_path(target_dev, 3))

    out_lines = []
    for ln in iso_dump.splitlines():
        if ln.startswith("last-lba:"):
            continue
        if ln.startswith("device:"):
            out_lines.append(f"device: {target_dev}")
            continue
        ln = re.sub(rf"^{iso_p1}\b", tgt_p1, ln)
        ln = re.sub(rf"^{iso_p2}\b", tgt_p2, ln)
        out_lines.append(ln)

    # Normalize existing p3 dump line to target p3 device path while keeping start/size/uuid/type/name
    normalized_p3 = re.sub(r"^\S+\s*:", f"{tgt_p3} :", p3_dump_line.strip())
    out_lines.append(normalized_p3)
    return "\n".join(out_lines) + "\n"


def build_templated_self_upgrade_sfdisk(iso_dump: str, iso_dev: Path, p3_dump_line: str) -> str:
    """Build device-name-independent sfdisk script with __DISK_DEV__ / __P*_DEV__ placeholders."""
    iso_p1 = re.escape(str(_partition_path(iso_dev, 1)))
    iso_p2 = re.escape(str(_partition_path(iso_dev, 2)))
    out_lines = []
    for ln in iso_dump.splitlines():
        if ln.startswith("last-lba:"):
            continue
        if ln.startswith("device:"):
            out_lines.append("device: __DISK_DEV__")
            continue
        ln = re.sub(rf"^{iso_p1}\b", "__P1_DEV__", ln)
        ln = re.sub(rf"^{iso_p2}\b", "__P2_DEV__", ln)
        out_lines.append(ln)
    normalized_p3 = re.sub(r"^\S+\s*:", "__P3_DEV__ :", p3_dump_line.strip())
    out_lines.append(normalized_p3)
    return "\n".join(out_lines) + "\n"


def _extract_p3_dump_line(dump_text: str) -> tuple[str, int]:
    for ln in dump_text.splitlines():
        if 'name="AIPE_PERSIST"' in ln or "3 :" in ln.split("uuid=")[0]:
            m_start = re.search(r"\bstart=\s*(\d+)", ln)
            if m_start and ("name=\"AIPE_PERSIST\"" in ln or LINUX_FS_GUID.lower() in ln.lower()):
                return ln, int(m_start.group(1))
    raise RuntimeError("No AIPE Partition 3 (AIPE_PERSIST) found on target USB device; run 'install' first")


def _write_iso_prefix(iso: Path, device: Path) -> None:
    if device.is_file():
        with iso.open("rb") as src, device.open("r+b") as dst:
            dst.seek(0)
            shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
        return
    subprocess.run(
        ["dd", f"if={iso}", f"of={device}", "bs=4M", "conv=fsync", "status=progress"],
        check=True,
    )


def _stage_persistence_tree(root: Path, *, workbuddy_deb: Path | None = None, dsh_dir: Path | None = None) -> None:
    (root / "persistence.conf").write_text(PERSISTENCE_CONF_TEXT, encoding="utf-8")
    (root / "aipe-data").mkdir(exist_ok=True)
    (root / "aipe-apps").mkdir(exist_ok=True)
    (root / "home" / "rw" / "user").mkdir(parents=True, exist_ok=True)
    (root / "opt" / "rw").mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        for owner_dir in (root / "aipe-data", root / "aipe-apps", root / "home" / "rw" / "user"):
            os.chown(owner_dir, 1000, 1000)

    if workbuddy_deb:
        deb = workbuddy_deb.resolve(strict=True)
        shutil.copy2(deb, root / "aipe-apps" / deb.name)
        if shutil.which("dpkg-deb"):
            with tempfile.TemporaryDirectory(prefix="aipe-wb-extract-") as tmp:
                run_cmd(["dpkg-deb", "-x", str(deb), tmp], timeout=120)
                wb_src = Path(tmp) / "opt" / "WorkBuddy"
                if wb_src.is_dir():
                    wb_dst = root / "opt" / "rw" / "WorkBuddy"
                    shutil.rmtree(wb_dst, ignore_errors=True)
                    shutil.copytree(wb_src, wb_dst, symlinks=True)

    if dsh_dir:
        src = dsh_dir.resolve(strict=True)
        dst = root / "opt" / "rw" / "aipe" / "deepseek-harness"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst, symlinks=True)


@contextmanager
def _mounted_p3(device: Path):
    """Mount Partition 3 read-write cleanly (handles block devices or loop-backed test files)."""
    with tempfile.TemporaryDirectory(prefix="aipe-usb-mnt-") as mnt:
        mnt_path = Path(mnt)
        if device.is_block_device():
            p3 = _partition_path(device, 3)
            run_cmd(["mount", str(p3), str(mnt_path)], timeout=30)
            try:
                yield mnt_path
            finally:
                run_cmd(["sync"], check=False, timeout=30)
                run_cmd(["umount", str(mnt_path)], check=False, timeout=30)
        else:
            layout = json.loads(run_cmd(["sfdisk", "--json", str(device)]).stdout)["partitiontable"]
            p3 = layout["partitions"][2]
            offset = int(p3["start"]) * int(layout.get("sectorsize", 512))
            sizelimit = int(p3["size"]) * int(layout.get("sectorsize", 512))
            run_cmd(["mount", "-o", f"loop,offset={offset},sizelimit={sizelimit}", str(device), str(mnt_path)], timeout=30)
            try:
                yield mnt_path
            finally:
                run_cmd(["sync"], check=False, timeout=30)
                run_cmd(["umount", str(mnt_path)], check=False, timeout=30)


def _format_and_populate_p3(device: Path, iso_bytes: int, p3_start_sector: int, *, workbuddy_deb: Path | None, dsh_dir: Path | None) -> dict:
    with tempfile.TemporaryDirectory(prefix="aipe-p3-stage-") as stage:
        stage_root = Path(stage)
        _stage_persistence_tree(stage_root, workbuddy_deb=workbuddy_deb, dsh_dir=dsh_dir)
        if device.is_block_device():
            p3 = _partition_path(device, 3)
            run_cmd(["wipefs", "-a", str(p3)], check=False, timeout=20)
            run_cmd(["mkfs.ext4", "-F", "-q", "-L", "persistence", "-d", str(stage_root), str(p3)], timeout=300)
            p3_uuid = run_cmd(["blkid", "-s", "UUID", "-o", "value", str(p3)], check=False).stdout.strip()
            p3_size = int(run_cmd(["blockdev", "--getsize64", str(p3)], check=False).stdout.strip() or 0)
            return {"partition": str(p3), "uuid": p3_uuid, "sizeBytes": p3_size, "startSector": p3_start_sector}

        layout = json.loads(run_cmd(["sfdisk", "--json", str(device)]).stdout)["partitiontable"]
        p3_meta = layout["partitions"][2]
        ss = int(layout.get("sectorsize", 512))
        p3_off = int(p3_meta["start"]) * ss
        p3_sz = int(p3_meta["size"]) * ss
        p3_img = Path(stage).parent / f"{device.name}.p3.ext4"
        try:
            run_cmd(["truncate", "-s", str(p3_sz), str(p3_img)], timeout=20)
            run_cmd(["mkfs.ext4", "-F", "-q", "-L", "persistence", "-d", str(stage_root), str(p3_img)], timeout=180)
            with device.open("r+b") as out, p3_img.open("rb") as src:
                out.seek(p3_off)
                shutil.copyfileobj(src, out, 4 * 1024 * 1024)
        finally:
            p3_img.unlink(missing_ok=True)
        return {"partition": f"{device}3", "uuid": p3_meta.get("uuid", ""), "sizeBytes": p3_sz, "startSector": p3_start_sector}


def cmd_list(_args) -> int:
    disks = _inspect_usb_candidates()
    print(json.dumps({"usbDisks": disks}, ensure_ascii=False, indent=2))
    return 0


def cmd_install(args) -> int:
    iso = Path(args.iso).resolve(strict=True)
    device = Path(args.device)
    _require_root(allow_image_file=device.is_file())
    meta = _verify_target_device(device, allow_file_image=device.is_file())
    iso_bytes = iso.stat().st_size
    p3_start = compute_p3_start_sector(iso_bytes, meta["size"], reserve_mib=args.reserve_mib)

    if not args.yes:
        ans = input(f"Overwrite ALL data on {device} ({meta.get('model', '').strip() or 'USB'}) with {iso.name} + AIPE_PERSIST? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("Aborted.")
            return 1

    _unmount_children(device)
    _write_iso_prefix(iso, device)
    _reread_partitions(device)

    base_dump = run_cmd(["sfdisk", "--dump", str(device)], timeout=20).stdout
    script = build_sfdisk_append_p3_script(base_dump, device, p3_start)
    run_cmd(["sfdisk", "--no-reread", str(device)], input_text=script, timeout=30)
    run_cmd(["sfdisk", "--verify", str(device)], timeout=20)
    _reread_partitions(device)

    p3_info = _format_and_populate_p3(
        device,
        iso_bytes,
        p3_start,
        workbuddy_deb=Path(args.workbuddy_deb) if args.workbuddy_deb else None,
        dsh_dir=Path(args.dsh_dir) if args.dsh_dir else None,
    )
    run_cmd(["sync"], check=False, timeout=60)
    print(json.dumps({
        "installed": True,
        "device": str(device),
        "iso": str(iso),
        "isoBytes": iso_bytes,
        "reservedHeadroomMib": (p3_start * 512) // (1024 * 1024),
        "persistencePartition": p3_info,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_upgrade_base(args) -> int:
    new_iso = Path(args.iso).resolve(strict=True)
    device = Path(args.device)
    _require_root(allow_image_file=device.is_file())
    _verify_target_device(device, allow_file_image=device.is_file())

    old_dump = run_cmd(["sfdisk", "--dump", str(device)], timeout=20).stdout
    p3_line, p3_start = _extract_p3_dump_line(old_dump)
    iso_bytes = new_iso.stat().st_size
    if iso_bytes > (p3_start * 512) - 1024 * 1024:
        raise ValueError(
            f"New ISO ({iso_bytes // (1024 * 1024)} MiB) does not fit before Partition 3 at sector {p3_start} ({(p3_start * 512) // (1024 * 1024)} MiB)"
        )

    if not args.yes:
        ans = input(f"Upgrade base OS on {device} from {new_iso.name} while preserving Partition 3 (AIPE_PERSIST)? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("Aborted.")
            return 1

    _unmount_children(device)
    _write_iso_prefix(new_iso, device)
    iso_dump = run_cmd(["sfdisk", "--dump", str(new_iso)], timeout=20).stdout
    merged = merge_base_iso_with_p3(iso_dump, new_iso, device, p3_line)
    run_cmd(["sfdisk", "--no-reread", str(device)], input_text=merged, timeout=30)
    run_cmd(["sfdisk", "--verify", str(device)], timeout=20)
    _reread_partitions(device)

    refreshed_dsh = False
    if args.refresh_dsh:
        with _mounted_p3(device) as mnt:
            dsh_upper = mnt / "opt" / "rw" / "aipe" / "deepseek-harness"
            if dsh_upper.exists():
                shutil.rmtree(dsh_upper)
                refreshed_dsh = True

    p3_label = ""
    if device.is_block_device():
        p3_label = run_cmd(["blkid", "-s", "LABEL", "-o", "value", str(_partition_path(device, 3))], check=False).stdout.strip()
    print(json.dumps({
        "upgradedBaseIso": True,
        "device": str(device),
        "iso": str(new_iso),
        "p3StartSector": p3_start,
        "p3LabelIntact": p3_label or "file_image",
        "refreshedDshOverlay": refreshed_dsh,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_upgrade_apps(args) -> int:
    device = Path(args.device)
    _require_root(allow_image_file=False)
    _verify_target_device(device, allow_file_image=False)
    old_dump = run_cmd(["sfdisk", "--dump", str(device)], timeout=20).stdout
    _extract_p3_dump_line(old_dump)
    _unmount_children(device)

    actions = []
    with _mounted_p3(device) as mnt:
        _stage_persistence_tree(
            mnt,
            workbuddy_deb=Path(args.workbuddy_deb) if args.workbuddy_deb else None,
            dsh_dir=Path(args.dsh_dir) if args.dsh_dir else None,
        )
        if args.workbuddy_deb:
            actions.append({"updated": "workbuddy", "deb": args.workbuddy_deb})
        if args.dsh_dir:
            actions.append({"updated": "deepseek-harness", "source": args.dsh_dir})
        for src_raw, dst_rel in args.copy or []:
            src = Path(src_raw).resolve(strict=True)
            rel = Path(dst_rel.lstrip("/"))
            if ".." in rel.parts:
                raise ValueError(f"Invalid relative destination path: {dst_rel}")
            dst = mnt / "aipe-apps" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
            if os.geteuid() == 0:
                os.chown(dst, 1000, 1000)
            actions.append({"copied": str(src), "dest": str(Path("/mnt/aipe-apps") / rel)})

    print(json.dumps({"upgradedApps": True, "device": str(device), "actions": actions}, ensure_ascii=False, indent=2))
    return 0


def cmd_live_status(_args) -> int:
    live = detect_live_boot_usb()
    disks = _inspect_usb_candidates()
    print(json.dumps({"liveUsb": live, "usbDisks": disks}, ensure_ascii=False, indent=2))
    return 0


def cmd_stage_self_upgrade(args) -> int:
    """Stage a verified base ISO into Partition 3 (.aipe-upgrade/) for unmounted initramfs flash on reboot."""
    new_iso = Path(args.iso).resolve(strict=True)
    disk = Path(args.disk) if args.disk else None
    if disk is None:
        live = detect_live_boot_usb()
        if not live or not live.get("dualPartition"):
            raise RuntimeError("Not booted from a dual-partition AIPE USB drive; specify --disk explicitly")
        disk = Path(live["disk"])
    else:
        _verify_target_device(disk, allow_file_image=disk.is_file())

    stage_base = Path(args.stage_dir).resolve() if args.stage_dir else Path("/mnt/aipe-usb")
    if not stage_base.is_dir():
        raise RuntimeError(f"Writable Partition 3 workspace not available at {stage_base} (boot with AIPE Live Persistence or pass --stage-dir)")

    old_dump = run_cmd(["sfdisk", "--dump", str(disk)], timeout=20).stdout
    p3_line, p3_start = _extract_p3_dump_line(old_dump)
    iso_bytes = new_iso.stat().st_size
    if iso_bytes > (p3_start * 512) - 1024 * 1024:
        raise ValueError(
            f"New ISO ({iso_bytes // (1024 * 1024)} MiB) exceeds reserved space before Partition 3 (sector {p3_start})"
        )
    iso_layout = json.loads(run_cmd(["sfdisk", "--json", str(new_iso)], timeout=15).stdout)["partitiontable"]
    if iso_layout.get("label") != "gpt" or len(iso_layout.get("partitions", [])) < 2:
        raise ValueError(f"ISO does not contain a valid GPT+EFI layout: {new_iso}")

    up_dir = stage_base / ".aipe-upgrade"
    up_dir.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(up_dir).free
    if free_bytes < iso_bytes + 64 * 1024 * 1024:
        raise RuntimeError(f"Insufficient free space in {up_dir} ({free_bytes // (1024*1024)} MiB)")

    iso_dump = run_cmd(["sfdisk", "--dump", str(new_iso)], timeout=20).stdout
    templated_sfdisk = build_templated_self_upgrade_sfdisk(iso_dump, new_iso, p3_line)
    iso_sha = _sha256_file(new_iso)

    pending_iso = up_dir / "pending.iso"
    tmp_iso = up_dir / ".pending.iso.part"
    shutil.copyfile(new_iso, tmp_iso)
    with tmp_iso.open("rb") as fh:
        os.fsync(fh.fileno())
    os.replace(tmp_iso, pending_iso)

    (up_dir / "pending.sfdisk").write_text(templated_sfdisk, encoding="utf-8")
    meta_text = (
        f"EXPECTED_SHA256={iso_sha}\n"
        f"EXPECTED_SIZE={iso_bytes}\n"
        f"P3_START_SECTOR={p3_start}\n"
        f"REFRESH_DSH={1 if args.refresh_dsh else 0}\n"
    )
    (up_dir / "pending.meta").write_text(meta_text, encoding="utf-8")
    if os.geteuid() == 0:
        for f in (up_dir, pending_iso, up_dir / "pending.sfdisk", up_dir / "pending.meta"):
            os.chown(f, 1000, 1000)

    print(json.dumps({
        "stagedSelfUpgrade": True,
        "disk": str(disk),
        "stageDir": str(up_dir),
        "expectedSha256": iso_sha,
        "expectedSize": iso_bytes,
        "p3StartSector": p3_start,
        "refreshDshOverlay": bool(args.refresh_dsh),
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="subcmd", required=True)

    sub.add_parser("list", help="List removable USB disks")
    sub.add_parser("live-status", help="Inspect current Live USB dual-partition status and removable disks")

    p_inst = sub.add_parser("install", help="Flash base ISO and create Partition 3 (AIPE_PERSIST)")
    p_inst.add_argument("iso", help="Path to aipe-live-amd64.iso")
    p_inst.add_argument("device", help="Target removable USB block device (e.g. /dev/sda)")
    p_inst.add_argument("--reserve-mib", type=int, default=DEFAULT_RESERVE_MIB, help="Start offset in MiB for Partition 3 (default 3072)")
    p_inst.add_argument("--workbuddy-deb", help="Optional local WorkBuddy .deb to pre-install on Partition 3")
    p_inst.add_argument("--dsh-dir", help="Optional external DeepSeek Harness runtime dir to place on Partition 3")
    p_inst.add_argument("-y", "--yes", action="store_true", help="Skip interactive confirmation")

    p_up = sub.add_parser("upgrade-base", help="Upgrade ONLY base ISO partitions while preserving Partition 3 data & apps")
    p_up.add_argument("iso", help="Path to newer aipe-live-amd64.iso")
    p_up.add_argument("device", help="Existing dual-partition AIPE USB block device")
    p_up.add_argument("--refresh-dsh", action="store_true", help="Remove Partition 3 DSH overlay override so base ISO DSH takes effect")
    p_up.add_argument("-y", "--yes", action="store_true", help="Skip interactive confirmation")

    p_apps = sub.add_parser("upgrade-apps", help="Update ONLY Partition 3 apps/DSH/tools without touching base ISO")
    p_apps.add_argument("device", help="Existing dual-partition AIPE USB block device")
    p_apps.add_argument("--dsh-dir", help="Updated DeepSeek Harness runtime directory")
    p_apps.add_argument("--workbuddy-deb", help="Updated WorkBuddy .deb package")
    p_apps.add_argument("--copy", nargs=2, action="append", metavar=("SRC", "REL_DEST"), help="Copy extra file/dir into /mnt/aipe-apps/<REL_DEST>")

    p_stg = sub.add_parser("stage-self-upgrade", help="Stage verified ISO onto Partition 3 for clean unmounted initramfs upgrade on reboot")
    p_stg.add_argument("iso", help="Path to verified newer aipe-live-amd64.iso")
    p_stg.add_argument("--disk", help="Override target USB disk (auto-detected when booted from Live USB)")
    p_stg.add_argument("--stage-dir", help="Override writable Partition 3 data dir (defaults to /mnt/aipe-usb)")
    p_stg.add_argument("--refresh-dsh", action="store_true", help="Clear old DSH overlay after self-upgrade so new base DSH activates")
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    handlers = {
        "list": cmd_list,
        "live-status": cmd_live_status,
        "install": cmd_install,
        "upgrade-base": cmd_upgrade_base,
        "upgrade-apps": cmd_upgrade_apps,
        "stage-self-upgrade": cmd_stage_self_upgrade,
    }
    try:
        return handlers[args.subcmd](args)
    except Exception as exc:
        print(f"AIPE_USB_ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
