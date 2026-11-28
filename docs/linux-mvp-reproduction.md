# Linux MVP 复现步骤

以下命令从仓库根目录运行。需要 README 中列出的 Docker、Python、QEMU、KVM 和 OVMF 工具。测试产物放在 `build/` 下。

## 验证开发用沙盒执行器

首次运行时生成三个 Debian 13 UEFI 单盘用例。已有用例可从下一组命令开始。

```sh
mkdir -p build
for fault in fstab grub initramfs; do
    ./test-fixtures/prepare-linux-fixture.py --case "$fault" "build/$fault-fixture.qcow2"
done
```

```sh
./qemu-sandbox/linux_mvp.py --collect-evidence \
    build/grub-fixture.qcow2 build/grub-inspection
./qemu-sandbox/linux_mvp.py --case fstab --strategy mount-nofail \
    build/fstab-fixture.qcow2 build/fstab-automatic
./qemu-sandbox/linux_mvp.py --case grub --strategy regenerate-grub \
    build/grub-fixture.qcow2 build/grub-automatic
./qemu-sandbox/linux_mvp.py --case initramfs --strategy rebuild-initramfs \
    build/initramfs-fixture.qcow2 build/initramfs-automatic
```

取证应生成 `evidence.json` 并输出 `AIPE_EVIDENCE_COLLECTED`。显式选择动作的三次开发试修应分别输出 `AIPE_FSTAB_MVP_PASS`、`AIPE_GRUB_MVP_PASS`、`AIPE_INITRAMFS_MVP_PASS`。修复后的串口日志应到达 `multi-user.target`，全新增量盘应重新出现原故障。查看 `base.sha256` 确认基础镜像前后哈希一致。重复运行时为结果另选目录。

## Live 桌面、中文输入和维修模式

```sh
AIPE_DESKTOP=gnome ./iso-builder/build-iso.sh build/gnome-live
./test-fixtures/launch-workbench.py --usb-boot --network \
    --initramfs build/initramfs-fixture.qcow2 build/gnome-live/aipe-live-amd64.iso \
    build/grub-fixture.qcow2 build/fstab-fixture.qcow2 build/gnome-usb-preview
```

QEMU 启动的是只读虚拟 U 盘，桌面分辨率为 1920×1080。检查 GNOME 为简体中文，背景是仓库随附的 AIPE 深色 SSD 壁纸，系统自动打开官方 DeepSeek Harness，底部 Dock 固定了 Harness 和磁盘。要复现本机图标和 Dock 外观，在构建前运行 `./iso-builder/export-gnome-profile.py build/gnome-profile`，并将 `AIPE_GNOME_PROFILE=build/gnome-profile` 加到构建命令前。

桌面默认启用 Rime 的「明月拼音·简化字」，初始为英文状态。在 GNOME 文件管理器的搜索框或 Chromium 的输入框轻按一次 `Shift`，输入 `nihao` 后确认候选词横排，再按空格提交「你好」。再轻按一次 `Shift` 并输入 `aipe`，确认直接输入英文。左右 `Shift` 均可切换。

在 Harness 登录或配置 DeepSeek API Key 后，选择「维修模式」，例如发送「检查 `/run/aipe-fixtures/grub-fixture.qcow2` 的启动失败。请根据证据判断原因，并在 QEMU 增量盘试修和验证」。也可填写其他独立 Debian QCOW2 的绝对路径。

在工具调用里检查 `inspect_linux_boot_failure` 返回原始证据与取证编号。`verify_linux_boot_repair` 的入参应包含同一编号、Harness 选定的动作和目标。核对结果目录中的 `harness.log`、配置差异以及 `base.sha256`。对 `fstab` 和 `initramfs` 可用相同流程，提供各自的样本路径。

## NTFS 只读验收

在宿主机安装 `ntfs-3g`，创建一块临时测试盘并写入样本文件。

```sh
truncate -s 64M build/ntfs-probe.img
mkntfs -F -Q -L AIPE_NTFS build/ntfs-probe.img
printf '%s\n' 'AIPE NTFS probe' > build/ntfs-probe.txt
ntfscp -f build/ntfs-probe.img build/ntfs-probe.txt /probe.txt
sha256sum build/ntfs-probe.img > build/ntfs-probe.sha256
```

在上面的 QEMU 会话运行时，通过 QMP 把这块测试盘接为 USB 设备。此处使用正常可写的虚拟块设备后端，以便单独验证 Live 系统的只读策略。

```sh
python3 - <<'PY'
import json
from pathlib import Path
import socket

with socket.socket(socket.AF_UNIX) as client:
    client.connect(str(Path('build/gnome-usb-preview/qmp.sock').resolve()))
    with client.makefile('rwb') as wire:
        json.loads(wire.readline())

        def command(name, **arguments):
            wire.write(json.dumps({'execute': name, 'arguments': arguments}).encode() + b'\n')
            wire.flush()
            for line in wire:
                reply = json.loads(line)
                if 'error' in reply:
                    raise RuntimeError(reply['error'])
                if 'return' in reply:
                    return
            raise RuntimeError('QMP disconnected')

        command('qmp_capabilities')
        command('blockdev-add', **{
            'driver': 'raw', 'node-name': 'aipe_ntfs_probe',
            'file': {'driver': 'file', 'filename': str(Path('build/ntfs-probe.img').resolve())},
        })
        command('device_add', driver='usb-storage', drive='aipe_ntfs_probe', id='aipe-ntfs-probe')
PY
```

在 Live 的终端中，核对 `lsblk` 的 `RO` 为 `1` 且初始没有挂载点。手动挂载后应能读取样本，文件写入和显式请求 `rw` 均应失败。

```sh
disk=$(readlink -f /dev/disk/by-label/AIPE_NTFS)
lsblk -o NAME,RO,FSTYPE,MOUNTPOINTS "$disk"
udisksctl mount -b "$disk"
findmnt -S "$disk" -o TARGET,FSTYPE,OPTIONS
mountpoint=$(findmnt -nr -S "$disk" -o TARGET)
cat "$mountpoint/probe.txt"
touch "$mountpoint/write-test"
udisksctl unmount -b "$disk"
udisksctl mount -b "$disk" -o rw
```

也可从 Dock 打开「磁盘」，在设备列表里选择 `AIPE_NTFS` 所在的虚拟 USB 盘。应用菜单可打开「系统监视器」。在终端用 `PATH=/usr/sbin:$PATH command -v smartctl testdisk photorec e2fsck fsck.fat fsck.exfat btrfs xfs_repair` 核对检查工具。

关闭 QEMU 后，从宿主机运行 `sha256sum -c build/ntfs-probe.sha256`，确认测试盘内容一致。
