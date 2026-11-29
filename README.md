# AIPE · AI 自动修复系统 U 盘

AIPE 以 Debian Live 为底座。当前 Linux MVP 由官方 DeepSeek Harness 读取启动证据、判断故障并选择修复，QEMU 工具执行只读采集、增量盘试修和启动验收。

## 桌面预览

![AIPE 中文 GNOME 桌面、DeepSeek Harness 维修模式和应用 Dock](docs/assets/aipe-desktop.png)

Debian 13 Live 从 QEMU 虚拟 U 盘启动后的 1920×1080 实拍。

## Linux MVP

在 amd64 Linux 上准备 Docker、Python 3.11+、curl、`guestfish`、QEMU 和 OVMF。ISO 在特权 Docker 容器内通过 `live-build` 构建，端到端验证需要宿主机 KVM。测试镜像通过只读共享传入 Live 环境，每轮启动使用独立的 `qcow2` 增量盘。修复后的来宾系统必须到达 `multi-user.target`，换回全新增量盘后必须重新出现原故障，且基础镜像的前后 SHA-256 必须一致。

构建默认使用 `debian:trixie-slim`。如需复用本机已有的 Debian 13 容器镜像，可通过 `AIPE_BUILDER_BASE` 指定。可用 `AIPE_BUILD_CACHE` 指定专用 Docker 卷，复用 `live-build` 下载缓存。以下命令从仓库根目录运行。

### `fstab` 引用缺失的 UUID

测试镜像的一条必需挂载项指向不存在的 UUID，Debian 因挂载失败进入 `emergency.target`。试修只在增量盘中注释这条测试项。

```sh
./iso-builder/build-iso.sh
./test-fixtures/prepare-fstab-fixture.py build/fstab-fixture.qcow2
./test-fixtures/run-live-demo.py build/aipe-live-amd64.iso build/fstab-fixture.qcow2 build/live-demo.log
```

开发时可在宿主机运行 `./qemu-sandbox/fstab_mvp.py --strategy disable-mount build/fstab-fixture.qcow2 build/fstab-direct`，保留每次启动的日志、`fstab.diff` 和 `base.sha256`。

### GRUB 指向不存在的内核

测试镜像的 `/boot/grub/grub.cfg` 指向不存在的内核，GRUB 在 Linux 启动前报 `file … not found`。试修读取 `/boot` 中的文件名和 GRUB 配置里的 initrd 引用，找到唯一匹配的内核路径后，只在增量盘里替换错误的 `linux` 条目。验收覆盖 Debian 13 的 UEFI 单盘测试镜像。

```sh
./iso-builder/build-iso.sh build/grub-live
./test-fixtures/prepare-linux-fixture.py --case grub build/grub-fixture.qcow2
./test-fixtures/run-live-demo.py --case grub build/grub-live/aipe-live-amd64.iso build/grub-fixture.qcow2 build/grub-live-demo.log
```

端到端通过时，串口日志包含 `AIPE_GRUB_MVP_PASS` 和 `AIPE_LIVE_DEMO_PASS`。重复验证时可复用测试镜像，并为串口日志指定新文件名。开发时可在宿主机运行 `./qemu-sandbox/linux_mvp.py --case grub --strategy restore-kernel-path build/grub-fixture.qcow2 build/grub-direct`，保留每次启动的日志、`grub.cfg.diff` 和 `base.sha256`。

### initramfs 找不到根分区

这份 Debian 13 UEFI 测试镜像在 GRUB 的内核参数里引用一个不存在的 `root=PARTUUID`。Linux 内核能加载，随后 initramfs 因找不到根分区进入救援 shell。试修以 GPT 的分区标识和 `fstab` 的根挂载记录为证据，仅在增量盘中替换错误的内核参数。

```sh
./test-fixtures/prepare-linux-fixture.py --case initramfs build/initramfs-fixture.qcow2
./qemu-sandbox/linux_mvp.py --case initramfs --strategy restore-root-partuuid \
    build/initramfs-fixture.qcow2 build/initramfs-direct
```

用例独立验证首次启动的 initramfs 报错、修复后启动到 `multi-user.target`、换回新增量盘后再次出现报错，以及基础镜像的前后 SHA-256。上面的命令使用确定性试修。

## DeepSeek Harness 维修模式

GNOME 使用简体中文（`zh_CN.UTF-8`），登录后直接打开官方 DeepSeek Harness。Harness 也固定在 Dock，界面和新会话默认使用中文「维修模式」。联网后在 Harness 中登录或配置 DeepSeek API Key，再选择模型和工作区。[DeepSeek Harness 使用指南](https://deepseek-harness.github.io/deepseek-harness/en/guide/quickstart)

对话中给出一个独立 QCOW2 文件的绝对路径，例如 `/media/user/RESCUE/debian.qcow2`。`inspect_linux_boot_failure` 返回串口、fstab、GRUB、已安装内核和根分区标识。Harness 根据证据判断故障。用户要求试修时，Harness 通过 `verify_linux_boot_repair` 提交取证编号、明确的修复动作和目标。执行器核对镜像哈希与目标，在独立增量盘执行动作并验证二次启动。日志、差异和镜像哈希保存在 `~/.local/state/aipe/`。

已验证的布局为 Debian 13 UEFI 单盘，根分区是第一分区上的 ext4。试修动作覆盖丢失的 `fstab` 挂载 UUID、GRUB 内核路径错误和 initramfs 根分区标识不匹配。

### GNOME 和虚拟 U 盘预览

```sh
AIPE_DESKTOP=gnome ./iso-builder/build-iso.sh build/gnome-live
./test-fixtures/launch-workbench.py --usb-boot --network \
    --initramfs build/initramfs-fixture.qcow2 build/gnome-live/aipe-live-amd64.iso \
    build/grub-fixture.qcow2 build/fstab-fixture.qcow2 build/gnome-usb-preview
```

预览使用 1920×1080 和 6 GiB 内存。QEMU 从只读虚拟 U 盘启动，通过 NAT 联网，并在 `/run/aipe-fixtures/` 提供三个只读样本。对话里可用 `fstab`、`grub` 或 `initramfs` 指定样本。GNOME 版包含 NetworkManager、常见无线固件和 Chromium，实际可用的 Wi-Fi 网卡取决于设备驱动与固件。

默认启用 Rime「明月拼音·简化字」，候选词横排，启动时为英文状态。轻按任一 `Shift` 切换中英文。切到中文后输入 `nihao` 并按空格可提交「你好」。

GNOME 默认使用 AIPE 深色壁纸。可选的本机外观导出依赖 GTK 4 的 Python GI 绑定，主题、图标和 Dock 配置保存在本地 `build/` 下。

```sh
./iso-builder/export-gnome-profile.py build/gnome-profile
AIPE_DESKTOP=gnome AIPE_GNOME_PROFILE=build/gnome-profile \
    ./iso-builder/build-iso.sh build/gnome-live-themed
```

GNOME Live 启动后关闭桌面自动挂载，并对常见本地块设备启用内核只读标志。通过文件管理器挂载时，UDisks 使用只读选项，ext3 和 ext4 跳过日志回放。镜像内置 `ntfs-3g`，可以只读打开 NTFS 卷和读取文件。QEMU 的基础镜像通过只读共享提供。

Dock 中的「磁盘」可查看设备和分区。应用菜单提供 GParted 和系统监视器。终端包含 Clonezilla（`ocs-sr`，配套 Partclone）、GNU ddrescue、`smartctl`、TestDisk、PhotoRec，以及 ext、FAT、exFAT、Btrfs 和 XFS 的检查工具。磁盘默认只读。

### AIPE 自动更新

GNOME 登录后会检查 AIPE 的稳定版。在应用菜单打开「AIPE 更新」，可以立即检查，或选择一个可写目录自动下载。私有仓库需要有权访问 `wirsbf/AIPE` 且具备 `Contents: Read` 权限的 GitHub 令牌，在应用中单独保存。令牌和下载目录保存在当前用户的本地配置里，普通 Live 会话重启后需要重新设置。

更新器验证下载大小和 GitHub 发布记录中的 SHA-256，通过校验后才生成带版本号的 ISO。使用下载的新 ISO 启动，即可进入新版 AIPE。

推送 `v0.1.0` 这样的版本标签后，GitHub Actions 会构建对应版本的 GNOME ISO，核对引导信息、镜像内版本、附件大小和 SHA-256，再发布稳定版。ISO 以 `aipe-live-amd64.iso` 的名称保存在 Release 附件中。手动运行工作流可以构建和校验，也可以用 `release_tag` 重试发布已有标签。本地未打标签的构建默认使用 `0.0.0`，也可显式指定版本。

```sh
AIPE_VERSION=0.1.0 AIPE_DESKTOP=gnome ./iso-builder/build-iso.sh build/release-v0.1.0
```

### 让 Agent 无人值守安装系统

在 DeepSeek Harness「维修模式」中描述安装任务，提供 ISO、输出目录和密码文件路径。

> 请用 `/media/user/RESCUE/debian-13-amd64-netinst.iso` 无人值守安装 Debian，输出到 `/home/user/debian-vm`，使用 `/home/user/.config/aipe/vm-password` 里的新虚拟机密码。请跟进安装结果。

Agent 检查 ISO、根据你的要求选择安装参数并启动任务，再根据任务编号查看进度。密码和可选的 Windows 产品密钥由安装工具直接读取，给 Agent 提供文件路径即可。凭据文件须归当前用户所有，且仅当前用户有权读取，例如权限 `0600`。

支持 Debian 13 amd64 netinst 和官方 Windows 11 英文 x64 安装 ISO。Debian 使用 preseed 并需要联网。安装 Windows 时可告诉 Agent 版本索引，也可以提供只读挂载后 `sources/install.wim` 或 `sources/install.esd` 的路径，让它查询可选版本。Windows 使用 UEFI、Secure Boot、虚拟 TPM 2.0 和 `Autounattend.xml`。安装状态提供 Debian 串口完成信号或 Windows 画面识别结果。

输出目录必须是新路径，并位于有足够剩余空间的可写位置。请保留新建的 `system.qcow2`、固件变量及 Windows 的 TPM 状态。安装介质以只读方式连接。安装需要 KVM，在 QEMU 预览中使用时还需要启用嵌套虚拟化，并给内层 VM 留出所需内存，Debian 使用 4 GiB，Windows 使用 8 GiB。

[Linux MVP 复现步骤](docs/linux-mvp-reproduction.md)涵盖 Harness 维修模式、三个沙盒用例、NTFS 只读验收、中文输入和桌面外观。

## 设计文档

- [总览与主架构设计](docs/architecture.md)
- [01 · Live 镜像构建与全硬件兼容方案](docs/01-live-image.md)
- [02 · QEMU 沙盒试开机与 Windows 防假蓝屏引擎](docs/02-qemu-sandbox.md)
- [03 · DeepSeek Harness 工具集与 GUI 工作台实现](docs/03-harness-and-gui.md)

## 目录

| 目录 | 用途 |
| --- | --- |
| [`docs/`](docs/) | Notion 架构总览与三个模块的设计文档 |
| [`iso-builder/`](iso-builder/) | Debian `live-build` 根目录，用于构建配置、引导菜单、包清单和镜像内配置 |
| [`iso-builder/deepseek-harness/`](iso-builder/deepseek-harness/) | 官方 Harness 维修模式与 QEMU 工具接入 |
| [`mcp-tools/`](mcp-tools/) | 只读诊断、沙盒试修和审批后写入工具 |
| [`qemu-sandbox/`](qemu-sandbox/) | 写时复制快照、QMP 遥测和 noVNC 桥接 |
| [`web-ui/`](web-ui/) | 双栏诊断工作台和审批界面 |
| [`test-fixtures/`](test-fixtures/) | 故障靶盘生成脚本与端到端回归测试 |
