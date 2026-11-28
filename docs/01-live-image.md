# 01\_Live镜像构建与全硬件兼容方案

[Notion 原文](https://app.notion.com/p/426a1570caad81709814ed07eac74a82)

返回主文档：[AI 自动修复系统 U 盘 — 总览与主架构设计（Master）](architecture.md)

## 一、底座选型与构建工具链

### 1. 选型结论

本方案选用 **Debian Stable（Bookworm）** 作为基础发行版，开启 **Backports** 存储库以提供较新的 LTS 内核（Linux 6.6+），结合官方 `live-build` 工具链构建可启动 ISO 镜像。

- **主部署方式**：优先通过 **Ventoy** 多引导框架部署到实体 U 盘，保持 ISO 镜像的完整性与更新灵活性。
- **WinPE 进阶并置**：在同一个 Ventoy U 盘中并置轻量化 WinPE ISO。当遇到必须依赖 Windows 原生 API、`DISM` 修复系统组件、`bcdboot` 重建引导或 `chkdsk` 修复损坏 NTFS 卷等极端场景时，可快速切换至 WinPE 环境承接深度修复任务。

### 2. 构建环境要求

推荐在独立的 **x86\_64 Linux 宿主机**（Debian/Ubuntu）或标准 **Docker 容器**中运行 `live-build` 工具链，以实现构建环境的隔离与完全可重复性（幂等性）。

- **宿主系统**：Debian 12（Bookworm）或 Ubuntu 22.04 LTS / 24.04 LTS
- **依赖软件包**：`live-build`, `debootstrap`, `squashfs-tools`, `xorriso`, `grub-pc-bin`, `grub-efi-amd64-bin`
- **权限与空间**：需要 `root` 权限及至少 20 GB 的可用临时磁盘空间。

### 3. 体积与内存预算控制

- **Live 主镜像（SquashFS）体积**：控制在 **1.8 GB – 2.5 GB**（包含 XFCE4 轻量桌面、Chromium 浏览器、QEMU/OVMF、Python 3 / Agent 运行时与全套救援工具）。
- **开机常驻内存（RAM）**：控制在 **1.0 GB – 1.5 GB**，确保在 8 GB 内存目标机上仍能为 QEMU 试开机预留 2–4 GB 物理内存。
- **离线小模型（4B–8B GGUF）分离存放**：**严禁将 LLM 模型文件打包进 SquashFS 主镜像**。所有离线模型必须存放在 Ventoy U 盘的独立数据分区中按需加载，防止开机全量载入内存导致 OOM。

## 二、全硬件兼容策略与核心软件包清单

| 子系统 | 兼容性挑战 | 解决方案与配置策略 | Debian 核心软件包清单 |
| --- | --- | --- | --- |
| **启动与 Secure Boot** | UEFI 固件限制、Secure Boot 签名拦截、Legacy BIOS 老旧机器 | 复用 Debian 官方签名的 `shim` 与 `grub` 链式加载器；同时支持 `x86_64-efi` 和 `i386-pc`。**严禁私自重编内核**以保留微软 CA 信任链 | `shim-signed`, `grub-efi-amd64-signed`, `grub-pc-bin`, `grub-common`, `linux-image-amd64` |
| **存储控制器** | NVMe、Intel VMD 模式下硬盘不可见、RAID 阵列、BitLocker 加密卷 | 在 `initramfs` 阶段打入 Linux 6.6+ 内核的 VMD 及 NVMe 驱动；集成主板 RAID、LVM、BitLocker 解锁与主流文件系统读写支持 | `nvme-cli`, `dmraid`, `mdadm`, `lvm2`, `cryptsetup`, `btrfs-progs`, `ntfs-3g`, `dosfstools`, `dislocker` |
| **显卡与显示** | NVIDIA 独显黑屏、老旧显卡驱动缺失 | 不打包闭源 NVIDIA 驱动。默认采用内核开源 KMS 驱动，GRUB 菜单提供 `nomodeset` 安全图形模式；配置显示服务失败自动降级至 TUI | `xserver-xorg-video-all`, `xserver-xorg-core`, `mesa-vulkan-drivers`, `libgl1-mesa-dri` |
| **网络与 Wi-Fi 兜底** | 新款 Wi-Fi 6/6E 网卡缺乏闭源固件、无有线网口 | 构建阶段显式开启 `non-free-firmware` 源引入全量无线固件；集成 Android / iOS USB 网络共享（Tethering）驱动 | `firmware-linux`, `firmware-iwlwifi`, `firmware-realtek`, `firmware-atheros`, `firmware-mediatek`, `network-manager`, `network-manager-gnome`, `usbmuxd`, `libimobiledevice-utils` |
| **桌面、输入与救援** | 缺少图形工具、无中文输入、无法离线诊断与试开机 | 采用 XFCE4 桌面 + LightDM 自动登录；集成 Fcitx5 中文输入法、Chromium、离线 OCR 与 QEMU/OVMF 沙盒 | `xfce4`, `xfce4-goodies`, `lightdm`, `chromium`, `fcitx5`, `fcitx5-chinese-addons`, `fonts-noto-cjk`, `gparted`, `smartmontools`, `testdisk`, `chntpw`, `libhivex-bin`, `python3-evtx`, `qemu-system-x86`, `ovmf`, `swtpm`, `novnc`, `websockify`, `tesseract-ocr` |

## 三、live-build 关键配置与构建脚本示例

### 1. 目录结构

```txt
live-build-root/
├── auto/
│   └── config
└── config/
    ├── bootloaders/
    │   └── grub-pc/
    ├── includes.chroot/
    │   └── etc/systemd/system/
    ├── package-lists/
    │   └── rescue.list.chroot
    └── archives/
        └── backports.list.chroot
```

### 2. 自动化配置脚本（`auto/config`）

```bash
#!/bin/sh
set -e

lb config noauto \
    --architecture amd64 \
    --distribution bookworm \
    --archive-areas "main contrib non-free non-free-firmware" \
    --parent-archive-areas "main contrib non-free non-free-firmware" \
    --apt-indices false \
    --apt-recommends false \
    --backports true \
    --bootloaders "grub-efi,grub-pc" \
    --debian-installer false \
    --iso-application "AI-Rescue-Live-OS" \
    --iso-volume "AI_RESCUE_LIVE" \
    --memtest none \
    "${@}"
```

### 3. GRUB 双启动菜单配置要点

```txt
menuentry "AI Rescue Live OS (Standard Graphics)" {
    linux /live/vmlinuz boot=live components quiet splash nvme_load=YES
    initrd /live/initrd.img
}

menuentry "AI Rescue Live OS (Safe Graphics Mode - nomodeset)" {
    linux /live/vmlinuz boot=live components quiet splash nomodeset xorg.config=safe nvme_load=YES
    initrd /live/initrd.img
}

menuentry "AI Rescue Live OS (Console TUI Rescue Mode)" {
    linux /live/vmlinuz boot=live components systemd.unit=multi-user.target nvme_load=YES
    initrd /live/initrd.img
}
```

## 四、持久化存储（Persistence）与高分屏/TUI 容错

### 1. 持久化分区设计

在 U 盘上划出卷标为 `persistence` 的 ext4 分区（或 Ventoy `persistence.dat` 镜像），在根目录放置 `persistence.conf` 实现选择性持久化：

```txt
/home/user bind,source=home-user
/etc/NetworkManager/system-connections bind,source=nm-connections
/var/log/rescue bind,source=rescue-logs
```

系统根目录 `/` 保持 SquashFS 只读纯净，仅持久化浏览器登录态、Wi-Fi 密码、加密保存的 DeepSeek API Key 与历史修复日志。

### 2. 高分屏（HiDPI）自动适配

```bash
#!/bin/bash
# /etc/X11/Xsession.d/98-autoscale
PRIMARY_DISP=$(xrandr | grep " connected primary" | awk '{ print $1 }')
[ -z "$PRIMARY_DISP" ] && PRIMARY_DISP=$(xrandr | grep " connected" | head -n 1 | awk '{ print $1 }')

if [ -n "$PRIMARY_DISP" ]; then
    HEIGHT=$(xrandr | grep "^$PRIMARY_DISP" | grep -oP '\d+x\d+\+\d+\+\d+' | cut -d'x' -f2 | cut -d'+' -f1)
    if [ "$HEIGHT" -ge 1440 ]; then
        echo "Xft.dpi: 144" | xrdb -merge
        xfconf-query -c xsettings -p /Gdk/WindowScalingFactor -n -t int -s 2
    else
        echo "Xft.dpi: 96" | xrdb -merge
        xfconf-query -c xsettings -p /Gdk/WindowScalingFactor -n -t int -s 1
    fi
fi
```

### 3. 三级桌面故障降级链

```txt
Level 1: XFCE Desktop + Full KMS (标准模式)
   │  (X Server 崩溃或 DRM 失败)
   ▼
Level 2: Safe Graphics - nomodeset (安全图形模式)
   │  (Display Manager 连续 2 次拉起失败)
   ▼
Level 3: Console TUI Rescue Console (自动切换 multi-user.target 并拉起 Python TUI)
```

## 五、真机兼容性验收矩阵

| 场景编号 | 硬件配置类型 | 代表机型/规格 | 核心验收标准 |
| --- | --- | --- | --- |
| **TC-01** | Intel VMD + Secure Boot 轻薄本 | Intel 13 代+ 轻薄本 | Secure Boot 开启下正常进入 GRUB；识别 VMD 模式 NVMe 硬盘；高分屏缩放正常 |
| **TC-02** | NVIDIA 独显台式机/游戏本 | RTX 3060 / 4060 等 | 默认内核不死屏；若遇异常，选择 `nomodeset` 安全图形模式可顺利进入 XFCE |
| **TC-03** | 无有线网口 + Wi-Fi 6E 笔记本 | Realtek RTL8852 / MediaTek MT7922 | NetworkManager 正常连接 Wi-Fi；插入 Android/iPhone 开 USB 共享网络自动通网 |
| **TC-04** | BitLocker 加密卷 + Win11 | Win11 专业版设备 | 成功识别加密卷属性；通过 `dislocker` 输入恢复密钥后可只读挂载并读取文件 |
| **TC-05** | Legacy BIOS 老旧 PC | 10 年前老旧主板/4 GB 内存 | Ventoy Legacy 模式下正常 MBR 引导；4 GB 内存环境下开机常驻占用 ≤ 1.5 GB |
