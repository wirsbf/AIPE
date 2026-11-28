#!/usr/bin/env python3
"""Open the GNOME Live workbench in QEMU with read-only fixtures and optional local inference."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qemu-sandbox"))
from linux_mvp import ovmf_firmware, validate_base


def launch(iso, fixtures, output, firmware, model_dir=None):
    if not iso.is_file():
        raise ValueError("Expected the GNOME Live ISO file")
    for image in fixtures.values():
        validate_base(image)
    if model_dir and not ((model_dir / "bin/llama-server").is_file() and (model_dir / "model.gguf").is_file()):
        raise ValueError("The model directory must contain bin/llama-server and model.gguf")
    output.mkdir(parents=True)
    share = output / "fixtures"
    share.mkdir()
    for case, image in fixtures.items():
        target = share / f"{case}-fixture.qcow2"
        shutil.copyfile(image, target)
        target.chmod(0o444)
    if model_dir:
        model_share = share / "agent-model"
        shutil.copytree(model_dir / "bin", model_share / "bin", symlinks=True)
        shutil.copyfile(model_dir / "model.gguf", model_share / "model.gguf")
    code, template = firmware
    variables = output / "live.vars.fd"
    shutil.copyfile(template, variables)
    escape = lambda path: str(path).replace(",", ",,")
    command = [
        "qemu-system-x86_64", "-name", "AIPE GNOME Live - Linux repair workbench",
        "-machine", "q35", "-accel", "kvm", "-cpu", "host", "-m", "8192" if model_dir else "6144", "-smp", "4",
        "-vga", "none", "-device", "virtio-vga,xres=1920,yres=1080",
        "-display", "gtk,zoom-to-fit=off", "-device", "qemu-xhci", "-device", "usb-tablet",
        "-serial", f"file:{output / 'live.log'}", "-monitor", "none", "-nic", "none", "-no-reboot",
        "-drive", f"if=pflash,format=raw,readonly=on,file={escape(code)}",
        "-drive", f"if=pflash,format=raw,file={escape(variables)}",
        "-drive", f"if=none,id=liveiso,media=cdrom,readonly=on,file={escape(iso)}",
        "-device", "ide-cd,drive=liveiso,bus=ide.2,bootindex=1",
        "-smbios", "type=1,product=AIPE-QEMU-Workbench",
        "-virtfs", f"local,path={escape(share)},mount_tag=aipe_fixtures,security_model=none,readonly=on",
        "-qmp", f"unix:{output / 'qmp.sock'},server=on,wait=off",
    ]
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
    parser.add_argument("--model-dir", type=Path, help="Share a llama-server and model.gguf for local inference")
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
               args.model_dir.resolve() if args.model_dir else None)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"GNOME Live preview failed: {error}\n")


if __name__ == "__main__":
    main()
