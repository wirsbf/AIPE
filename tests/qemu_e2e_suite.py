#!/usr/bin/env python3
"""Multi-angle realistic QEMU/KVM/OVMF verification suite for AIPE Live ISO."""

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "qemu-sandbox"))
from linux_mvp import ovmf_firmware  # noqa: E402

QMP_KEY_MAP = {
    " ": "spc", "\n": "ret", "/": "slash", "-": "minus", "_": "shift-minus",
    ".": "dot", ">": "shift-dot", ",": "comma", "<": "shift-comma", "=": "equal",
    "+": "shift-equal", "|": "shift-backslash", "&": "shift-7",
    ":": "shift-semicolon", ";": "semicolon", '"': "shift-apostrophe", "'": "apostrophe",
    "~": "shift-grave_accent", "(": "shift-9", ")": "shift-0", "?": "shift-slash",
    "!": "shift-1", "*": "shift-8",
}


def qmp_call(qmp_sock: Path, cmd: str, **args) -> dict:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(str(qmp_sock))
        with sock.makefile("rwb") as wire:
            json.loads(wire.readline())

            def _send(name: str, arguments: dict | None = None) -> dict:
                payload = {"execute": name}
                if arguments:
                    payload["arguments"] = arguments
                wire.write((json.dumps(payload) + "\n").encode("utf-8"))
                wire.flush()
                for line in wire:
                    msg = json.loads(line)
                    if "error" in msg:
                        raise RuntimeError(msg["error"])
                    if "return" in msg:
                        return msg["return"]
                raise RuntimeError("QMP disconnected")

            _send("qmp_capabilities")
            return _send(cmd, args)


def qmp_send_keys(qmp_sock: Path, keys: list[str], hold_ms: int = 40) -> None:
    qmp_call(qmp_sock, "send-key", keys=[{"type": "qcode", "data": k} for k in keys], **{"hold-time": hold_ms})


def qmp_type_text(qmp_sock: Path, text: str) -> None:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(30)
        sock.connect(str(qmp_sock))
        with sock.makefile("rwb") as wire:
            json.loads(wire.readline())

            def _send(name: str, arguments: dict | None = None) -> dict:
                payload = {"execute": name}
                if arguments:
                    payload["arguments"] = arguments
                wire.write((json.dumps(payload) + "\n").encode("utf-8"))
                wire.flush()
                for line in wire:
                    msg = json.loads(line)
                    if "error" in msg:
                        raise RuntimeError(msg["error"])
                    if "return" in msg:
                        return msg["return"]
                raise RuntimeError("QMP disconnected")

            _send("qmp_capabilities")
            for ch in text:
                if ch in QMP_KEY_MAP:
                    k = QMP_KEY_MAP[ch]
                    keys = [{"type": "qcode", "data": p} for p in k.split("-")]
                elif ch.isupper():
                    keys = [{"type": "qcode", "data": "shift"}, {"type": "qcode", "data": ch.lower()}]
                else:
                    keys = [{"type": "qcode", "data": ch}]
                _send("send-key", {"keys": keys, "hold-time": 20})
                time.sleep(0.025)


def capture_png(qmp_sock: Path, png_path: Path) -> None:
    ppm = png_path.with_suffix(".ppm")
    qmp_call(qmp_sock, "screendump", filename=str(ppm))
    subprocess.run(["magick", str(ppm), str(png_path)], check=True, timeout=15)
    ppm.unlink(missing_ok=True)


def wait_for_qmp(qmp_sock: Path, timeout: int = 30, stderr_log: Path | None = None) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if qmp_sock.exists():
            try:
                qmp_call(qmp_sock, "query-status")
                return
            except Exception:
                pass
        time.sleep(0.25)
    err_detail = ""
    if stderr_log and stderr_log.is_file():
        err_detail = f" stderr={stderr_log.read_text(errors='replace')[:800]}"
    raise RuntimeError(f"QMP socket not ready: {qmp_sock}{err_detail}")


def verify_iso_structure(iso: Path) -> None:
    size = iso.stat().st_size
    assert 0 < size < 2 * 1024 * 1024 * 1024, f"ISO size {size} exceeds 2 GiB limit"
    el_torito = subprocess.check_output(["xorriso", "-indev", str(iso), "-report_el_torito", "plain"], text=True, stderr=subprocess.DEVNULL)
    assert "UEFI" in el_torito
    subprocess.run(["sfdisk", "--verify", str(iso)], check=True, stdout=subprocess.DEVNULL)
    layout = json.loads(subprocess.check_output(["sfdisk", "--json", str(iso)], text=True))
    pt = layout["partitiontable"]
    assert pt["label"] == "gpt"
    types = {p["type"].lower() for p in pt["partitions"]}
    assert "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" in types, "Missing EFI System Partition in GPT"

    with tempfile.TemporaryDirectory() as tmp:
        grub_cfg = Path(tmp) / "grub.cfg"
        pkgs = Path(tmp) / "packages"
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", "/boot/grub/grub.cfg", str(grub_cfg)], check=True, stderr=subprocess.DEVNULL)
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", "/live/filesystem.packages", str(pkgs)], check=True, stderr=subprocess.DEVNULL)
        grub_text = grub_cfg.read_text()
        for entry in ("AIPE Safe Graphics (nomodeset)", "AIPE Live (Persistence)", "AIPE Console Rescue (dsh)"):
            assert entry in grub_text, f"Missing GRUB entry: {entry}"
        pkg_text = pkgs.read_text()
        for pkg in ("plymouth", "dislocker", "chntpw", "libhivex-bin", "usbmuxd", "libimobiledevice-utils", "curl"):
            assert f"\n{pkg}\t" in "\n" + pkg_text or f"\n{pkg}:" in "\n" + pkg_text, f"Missing package in ISO: {pkg}"
    print(f"ISO_STRUCTURE_OK ({size} bytes)")


def create_synthetic_disks(work: Path) -> tuple[Path, Path]:
    """Create realistic GPT NVMe Linux disk and GPT SATA Windows-EFI disk."""
    nvme_img = work / "nvme-linux.img"
    sata_img = work / "sata-win.img"

    # 1. NVMe Linux disk: p1=FAT32 EFI (36M), p2=ext4 root (64M)
    subprocess.run(["truncate", "-s", "112M", str(nvme_img)], check=True)
    subprocess.run(
        ["sfdisk", str(nvme_img)],
        input="label: gpt\nsize=36M, type=U\nsize=64M, type=L\n",
        text=True, check=True, stdout=subprocess.DEVNULL,
    )
    esp = work / "esp.fat"
    root_ext4 = work / "root.ext4"
    root_dir = work / "root_fs"
    (root_dir / "etc").mkdir(parents=True)
    (root_dir / "boot/grub").mkdir(parents=True)
    (root_dir / "etc/os-release").write_text('PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\n')
    (root_dir / "etc/fstab").write_text("UUID=6ecada8a-7cf5-4dfe-9119-a947918bd4b0 /mnt/missing ext4 defaults 0 0\n")
    (root_dir / "boot/grub/grub.cfg").write_text("linux /boot/vmlinuz-6.12 root=UUID=1111 ro quiet\n")
    subprocess.run(["truncate", "-s", "36M", str(esp)], check=True)
    subprocess.run(["mkfs.vfat", "-F", "32", str(esp)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["mmd", "-i", str(esp), "::/EFI", "::/EFI/debian"], check=True)
    subprocess.run(["truncate", "-s", "64M", str(root_ext4)], check=True)
    subprocess.run(["mkfs.ext4", "-q", "-d", str(root_dir), str(root_ext4)], check=True)

    nvme_layout = json.loads(subprocess.check_output(["sfdisk", "--json", str(nvme_img)], text=True))["partitiontable"]
    ss = nvme_layout["sectorsize"]
    p1_off = nvme_layout["partitions"][0]["start"] * ss
    p2_off = nvme_layout["partitions"][1]["start"] * ss
    with nvme_img.open("r+b") as out:
        out.seek(p1_off)
        out.write(esp.read_bytes())
        out.seek(p2_off)
        out.write(root_ext4.read_bytes())

    # 2. SATA Windows-like GPT disk with EFI bootmgfw.efi
    subprocess.run(["truncate", "-s", "48M", str(sata_img)], check=True)
    subprocess.run(["sfdisk", str(sata_img)], input="label: gpt\nsize=36M, type=U\n", text=True, check=True, stdout=subprocess.DEVNULL)
    win_esp = work / "win_esp.fat"
    subprocess.run(["truncate", "-s", "36M", str(win_esp)], check=True)
    subprocess.run(["mkfs.vfat", "-F", "32", str(win_esp)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["mmd", "-i", str(win_esp), "::/EFI", "::/EFI/Microsoft", "::/EFI/Microsoft/Boot"], check=True)
    dummy = work / "bootmgfw.efi"
    dummy.write_bytes(b"MZ" + b"\x00" * 62)
    subprocess.run(["mcopy", "-i", str(win_esp), str(dummy), "::/EFI/Microsoft/Boot/bootmgfw.efi"], check=True)
    sata_layout = json.loads(subprocess.check_output(["sfdisk", "--json", str(sata_img)], text=True))["partitiontable"]
    with sata_img.open("r+b") as out:
        out.seek(sata_layout["partitions"][0]["start"] * sata_layout["sectorsize"])
        out.write(win_esp.read_bytes())

    return nvme_img, sata_img


def run_desktop_and_plymouth_test(iso: Path, artifacts: Path) -> None:
    """Boot ISO from virtual USB with NAT, capture Plymouth boot/shutdown & GNOME desktop screenshots."""
    code, template = ovmf_firmware()
    with tempfile.TemporaryDirectory(prefix="aipe-desktop-test-") as tmp:
        tmp_path = Path(tmp)
        vars_fd = tmp_path / "vars.fd"
        shutil.copyfile(template, vars_fd)
        qmp_sock = tmp_path / "qmp.sock"
        serial_log = tmp_path / "desktop.serial.log"
        block = json.dumps({
            "driver": "raw", "node-name": "liveiso", "read-only": True,
            "file": {"driver": "file", "filename": str(iso), "read-only": True},
        })
        cmd = [
            "qemu-system-x86_64", "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-m", "6144", "-smp", "4",
            "-vga", "none", "-device", "virtio-vga,xres=1920,yres=1080",
            "-display", "none", "-device", "qemu-xhci", "-device", "usb-tablet",
            "-serial", f"file:{serial_log}", "-nic", "user,model=virtio-net-pci", "-no-reboot",
            "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
            "-drive", f"if=pflash,format=raw,file={vars_fd}",
            "-blockdev", block, "-device", "usb-storage,drive=liveiso,bootindex=1,removable=true",
            "-qmp", f"unix:{qmp_sock},server=on,wait=off",
        ]
        stderr_log = artifacts / "desktop_qemu_stderr.log"
        err_fh = stderr_log.open("w", encoding="utf-8")
        vm = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err_fh)
        try:
            wait_for_qmp(qmp_sock, timeout=30, stderr_log=stderr_log)
            # 1. Capture GRUB menu & early Plymouth boot splash
            time.sleep(5.0)
            capture_png(qmp_sock, artifacts / "01_grub_menu.png")
            qmp_send_keys(qmp_sock, ["ret"])
            for idx, wait_s in enumerate((2.5, 4.0, 5.0), start=2):
                time.sleep(wait_s)
                capture_png(qmp_sock, artifacts / f"0{idx}_plymouth_boot.png")

            # 2. Wait for GNOME + DeepSeek Harness autostart
            time.sleep(28)
            capture_png(qmp_sock, artifacts / "05_gnome_desktop.png")

            # 3. Open GNOME Overview (Super_L) to inspect Dock, WorkBuddy, and PE tools
            qmp_send_keys(qmp_sock, ["meta_l"])
            time.sleep(2.5)
            capture_png(qmp_sock, artifacts / "06_gnome_overview.png")

            # 4. Trigger ACPI poweroff & capture Plymouth shutdown animation
            qmp_call(qmp_sock, "system_powerdown")
            for idx, wait_s in enumerate((1.2, 1.5)):
                time.sleep(wait_s)
                if vm.poll() is None:
                    capture_png(qmp_sock, artifacts / f"07_plymouth_shutdown_{idx}.png")
            vm.wait(timeout=45)
        finally:
            if vm.poll() is None:
                vm.terminate()
                vm.wait(timeout=10)
            err_fh.close()
    print("DESKTOP_AND_PLYMOUTH_QEMU_OK")


def run_guest_console_e2e(iso: Path, work: Path, artifacts: Path) -> None:
    """Boot ISO into Console Rescue entry, mount synthetic NVMe+SATA+9p, and run guest_verify.sh."""
    code, template = ovmf_firmware()
    nvme_img, sata_img = create_synthetic_disks(work)
    share = work / "share"
    share.mkdir(exist_ok=True)
    shutil.copyfile(REPO / "tests/guest_verify.sh", share / "guest_verify.sh")
    subprocess.run(
        [
            "magick", "-size", "960x220", "xc:white", "-fill", "black",
            "-pointsize", "34", "-gravity", "center",
            "-annotate", "+0+0", "INACCESSIBLE_BOOT_DEVICE\\n0x0000007B storahci.sys",
            str(share / "bsod_probe.png"),
        ],
        check=True,
    )
    seed = REPO / "build/debian13-seed.qcow2"
    if seed.is_file():
        shutil.copyfile(seed, share / "debian13-seed.qcow2")
        shutil.copyfile(REPO / "test-fixtures/prepare-linux-fixture.py", share / "prepare-linux-fixture.py")
        shutil.copyfile(REPO / "qemu-sandbox/linux_mvp.py", share / "linux_mvp.py")

    vars_fd = work / "console.vars.fd"
    shutil.copyfile(template, vars_fd)
    qmp_sock = work / "console.qmp.sock"
    serial_log = artifacts / "guest_e2e_serial.log"
    block = json.dumps({
        "driver": "raw", "node-name": "liveiso", "read-only": True,
        "file": {"driver": "file", "filename": str(iso), "read-only": True},
    })
    cmd = [
        "qemu-system-x86_64", "-machine", "q35", "-accel", "kvm", "-cpu", "host",
        "-m", "8192", "-smp", "4",
        "-vga", "none", "-device", "virtio-vga,xres=1280,yres=720",
        "-display", "none", "-device", "qemu-xhci", "-device", "usb-tablet",
        "-serial", f"file:{serial_log}", "-nic", "user,model=virtio-net-pci", "-no-reboot",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
        "-drive", f"if=pflash,format=raw,file={vars_fd}",
        "-blockdev", block, "-device", "usb-storage,drive=liveiso,bootindex=1,removable=true",
        "-drive", f"file={nvme_img},if=none,id=nvmedrv,format=raw",
        "-device", "nvme,drive=nvmedrv,serial=AIPE_NVME_TEST",
        "-drive", f"file={sata_img},if=none,id=satadrv,format=raw",
        "-device", "ide-hd,drive=satadrv,bus=ide.0",
        "-virtfs", f"local,path={share},mount_tag=aipe_fixtures,security_model=none,readonly=on",
        "-qmp", f"unix:{qmp_sock},server=on,wait=off",
    ]
    stderr_log = artifacts / "console_qemu_stderr.log"
    err_fh = stderr_log.open("w", encoding="utf-8")
    vm = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err_fh)
    try:
        wait_for_qmp(qmp_sock, timeout=30, stderr_log=stderr_log)
        time.sleep(5.0)
        # Select 5th GRUB entry ("AIPE Console Rescue (dsh)")
        for _ in range(5):
            qmp_send_keys(qmp_sock, ["down"])
            time.sleep(0.2)
        qmp_send_keys(qmp_sock, ["ret"])

        # Wait for multi-user.target + tty1 autologin prompt
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if serial_log.is_file() and "login:" in serial_log.read_text(errors="replace"):
                break
            time.sleep(1.0)
        time.sleep(6.0)
        capture_png(qmp_sock, artifacts / "08_console_login.png")

        # Run guest_verify.sh on tty1 (live user autologin)
        cmd_str = "sudo mkdir -p /mnt/t && sudo mount -t 9p -o ro,trans=virtio aipe_fixtures /mnt/t && bash /mnt/t/guest_verify.sh 2>&1 | sudo tee -a /dev/ttyS0 ; sudo poweroff\n"
        qmp_type_text(qmp_sock, cmd_str)

        deadline = time.monotonic() + 240
        while time.monotonic() < deadline and vm.poll() is None:
            if serial_log.is_file():
                txt = serial_log.read_text(errors="replace")
                if "AIPE_GUEST_E2E_ALL_PASS" in txt:
                    break
            time.sleep(2.0)

        txt = serial_log.read_text(errors="replace") if serial_log.is_file() else ""
        if "AIPE_GUEST_E2E_ALL_PASS" not in txt:
            raise RuntimeError(f"Guest E2E did not emit AIPE_GUEST_E2E_ALL_PASS; see {serial_log}")
    finally:
        if vm.poll() is None:
            vm.terminate()
            vm.wait(timeout=10)
        err_fh.close()
    print("GUEST_CONSOLE_E2E_OK")


def run_safe_graphics_test(iso: Path, artifacts: Path) -> None:
    """Verify GRUB 'AIPE Safe Graphics (nomodeset)' boots into GNOME cleanly."""
    code, template = ovmf_firmware()
    with tempfile.TemporaryDirectory(prefix="aipe-nomodeset-") as tmp:
        tmp_path = Path(tmp)
        vars_fd = tmp_path / "vars.fd"
        shutil.copyfile(template, vars_fd)
        qmp_sock = tmp_path / "qmp.sock"
        cmd = [
            "qemu-system-x86_64", "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-m", "4096", "-smp", "4",
            "-vga", "none", "-device", "virtio-vga,xres=1280,yres=720", "-display", "none",
            "-device", "qemu-xhci", "-device", "usb-tablet",
            "-nic", "none", "-no-reboot",
            "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
            "-drive", f"if=pflash,format=raw,file={vars_fd}",
            "-drive", f"if=none,id=liveiso,media=cdrom,readonly=on,file={iso}",
            "-device", "ide-cd,drive=liveiso,bus=ide.2,bootindex=1",
            "-qmp", f"unix:{qmp_sock},server=on,wait=off",
        ]
        stderr_log = artifacts / "safe_graphics_stderr.log"
        err_fh = stderr_log.open("w", encoding="utf-8")
        vm = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err_fh)
        try:
            wait_for_qmp(qmp_sock, timeout=30, stderr_log=stderr_log)
            grub_probe = artifacts / "08a_safe_graphics_grub_wait.png"
            deadline = time.monotonic() + 18.0
            while time.monotonic() < deadline:
                time.sleep(0.5)
                capture_png(qmp_sock, grub_probe)
                if grub_probe.stat().st_size > 25_000:
                    break
            time.sleep(0.5)
            # 4th entry (index 3): AIPE Safe Graphics (nomodeset)
            for _ in range(3):
                qmp_send_keys(qmp_sock, ["down"])
                time.sleep(0.35)
            capture_png(qmp_sock, artifacts / "08b_safe_graphics_grub.png")
            qmp_send_keys(qmp_sock, ["ret"])
            time.sleep(44)
            desktop_png = artifacts / "09_safe_graphics_desktop.png"
            capture_png(qmp_sock, desktop_png)
            assert desktop_png.stat().st_size > 150_000, f"Safe Graphics desktop image unexpectedly small: {desktop_png.stat().st_size}"
        finally:
            if vm.poll() is None:
                vm.terminate()
                vm.wait(timeout=10)
            err_fh.close()
    print("SAFE_GRAPHICS_NOMODESET_OK")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("--only", choices=("all", "desktop", "console", "safe-graphics"), default="all")
    args = parser.parse_args()
    iso = args.iso.resolve(strict=True)
    artifacts = args.artifacts.resolve()
    artifacts.mkdir(parents=True, exist_ok=True)

    verify_iso_structure(iso)
    if args.only in ("all", "desktop"):
        run_desktop_and_plymouth_test(iso, artifacts)
    if args.only in ("all", "console"):
        with tempfile.TemporaryDirectory(prefix="aipe-disks-") as work:
            run_guest_console_e2e(iso, Path(work), artifacts)
    if args.only in ("all", "safe-graphics"):
        run_safe_graphics_test(iso, artifacts)
    print("ALL_QEMU_E2E_SUITE_PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
