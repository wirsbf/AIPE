#!/usr/bin/env python3
"""Open the AIPE DeepSeek Harness desktop in QEMU with read-only fixtures."""

import argparse
import json
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qemu-sandbox"))
from linux_mvp import ovmf_firmware, validate_base


def detect_loopback_proxy_port() -> int | None:
    for key in ("https_proxy", "http_proxy", "HTTPS_PROXY", "HTTP_PROXY"):
        val = os.environ.get(key, "").strip()
        m = re.match(r"^https?://(?:127\.0\.0\.1|localhost):(\d+)/?$", val)
        if m:
            return int(m.group(1))
    return None


def default_ram_mib() -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return 8192 if (int(line.split()[1]) // 1024) >= 16384 else 6144
    except OSError:
        pass
    return 6144


def launch(iso, fixtures, output, firmware, *, usb_boot=False, network=False, display="sdl", memory_mib=6144):
    if not iso.is_file():
        raise ValueError("Expected the GNOME Live ISO file")
    for image in fixtures.values():
        validate_base(image)
    output.mkdir(parents=True)
    share = output / "fixtures"
    share.mkdir()
    for case, image in fixtures.items():
        target = share / f"{case}-fixture.qcow2"
        shutil.copyfile(image, target)
        target.chmod(0o444)
    code, template = firmware
    variables = output / "live.vars.fd"
    shutil.copyfile(template, variables)
    escape = lambda path: str(path).replace(",", ",,")
    if usb_boot:
        block = json.dumps({
            "driver": "raw", "node-name": "liveiso", "read-only": True,
            "file": {"driver": "file", "filename": str(iso), "read-only": True},
        })
        boot_device = ["-blockdev", block, "-device", "usb-storage,drive=liveiso,bootindex=1,removable=true"]
    else:
        boot_device = [
            "-drive", f"if=none,id=liveiso,media=cdrom,readonly=on,file={escape(iso)}",
            "-device", "ide-cd,drive=liveiso,bus=ide.2,bootindex=1",
        ]
    display_arg = "gtk,zoom-to-fit=off" if display == "gtk" else display
    proxy_port = detect_loopback_proxy_port() if network else None
    nic_arg = "none"
    if network:
        nic_arg = "user,model=virtio-net-pci"
        if proxy_port is not None:
            nic_arg += f",guestfwd=tcp:10.0.2.100:{proxy_port}-tcp:127.0.0.1:{proxy_port}"
    command = [
        "qemu-system-x86_64", "-name", "AIPE GNOME Live - DeepSeek Harness",
        "-machine", "q35", "-accel", "kvm", "-cpu", "host", "-m", str(memory_mib), "-smp", "4",
        "-vga", "none", "-device", "virtio-vga,xres=1920,yres=1080",
        "-display", display_arg, "-device", "qemu-xhci", "-device", "usb-tablet",
        "-serial", f"file:{output / 'live.log'}", "-monitor", "none",
        "-nic", nic_arg, "-no-reboot",
        "-drive", f"if=pflash,format=raw,readonly=on,file={escape(code)}",
        "-drive", f"if=pflash,format=raw,file={escape(variables)}",
        *boot_device,
        "-smbios", "type=1,product=AIPE-QEMU-Workbench",
        "-virtfs", f"local,path={escape(share)},mount_tag=aipe_fixtures,security_model=none,readonly=on",
        "-qmp", f"unix:{output / 'qmp.sock'},server=on,wait=off",
    ]
    if proxy_port is not None:
        print(f"Host proxy forwarded inside guest via http://10.0.2.100:{proxy_port}", flush=True)
    print(f"Opening AIPE GNOME Live. Serial log: {output / 'live.log'}", flush=True)
    subprocess.run(command, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path)
    parser.add_argument("grub", type=Path)
    parser.add_argument("fstab", type=Path)
    parser.add_argument("output", type=Path, help="A new directory for the preview VM artifacts")
    parser.add_argument("--ovmf-dir", type=Path, help="Use Debian OVMF files from this directory")
    parser.add_argument("--initramfs", type=Path, help="Share an initramfs missing-root fixture")
    parser.add_argument("--usb-boot", action="store_true", help="Boot the ISO from a read-only virtual USB drive")
    parser.add_argument("--network", action="store_true", help="Enable outbound networking through QEMU NAT")
    parser.add_argument("--display", choices=("sdl", "gtk", "none"), default="sdl", help="QEMU display backend")
    parser.add_argument("--memory", type=int, default=default_ram_mib(), help="Preview VM RAM in MiB")
    args = parser.parse_args()
    try:
        firmware = ovmf_firmware() if args.ovmf_dir is None else (
            args.ovmf_dir.resolve() / "OVMF_CODE_4M.fd",
            args.ovmf_dir.resolve() / "OVMF_VARS_4M.fd",
        )
        fixtures = {"grub": args.grub.resolve(), "fstab": args.fstab.resolve()}
        if args.initramfs:
            fixtures["initramfs"] = args.initramfs.resolve()
        launch(args.iso.resolve(), fixtures, args.output.resolve(), firmware,
               usb_boot=args.usb_boot, network=args.network, display=args.display, memory_mib=args.memory)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"GNOME Live preview failed: {error}\n")


if __name__ == "__main__":
    main()
