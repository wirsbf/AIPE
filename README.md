# AIPE · AI 系统救援 U 盘

AIPE 是基于 Debian 13 Live 的中文 GNOME 救援环境。AIPE 从 DeepSeek 官方源码构建 Linux 桌面版 Harness。Agent 读取启动证据、判断故障并选择修复动作，QEMU 用独立增量盘试修并验证二次启动。

## 快速开始

1. 准备用于 UEFI 启动的 AIPE 混合 ISO。从当前源码构建的镜像包含 GPT 和 EFI 系统分区。已发布的 `v0.1.0` 使用的是光盘引导布局。[GitHub Releases](https://github.com/wirsbf/AIPE/releases) · [构建说明](docs/build-and-release.md)
2. 将 ISO 原样写入 U 盘，重启时在启动菜单选择 U 盘的 UEFI 启动项。[制盘步骤](docs/user-guide.md#制作启动-u-盘)
3. 联网后，在自动打开的 DeepSeek Harness 桌面应用中登录或配置 DeepSeek API Key。新会话默认使用中文「维修模式」。打开应用列表中的「PE 维护工具」即可使用磁盘和诊断工具。[使用说明](docs/user-guide.md)

## 当前能力

| 功能 | 当前范围 |
| --- | --- |
| 启动诊断与试修 | Debian 13 UEFI 单盘 QCOW2，覆盖 `fstab` 挂载失败、GRUB 内核路径错误和 initramfs 找不到根分区 |
| 磁盘与数据救援 | 磁盘默认只读，支持读取 NTFS，提供 GParted、Clonezilla、GNU ddrescue、TestDisk、PhotoRec 和 Grsync |
| 系统诊断 | GSmartControl、Hardinfo2、GNOME 日志、磁盘空间分析、NVMe 检查和网络诊断 |
| 无人值守安装 | Agent 编排 Debian 13 或 Windows 11 安装，写入新建的 QEMU 虚拟磁盘 |
| AIPE 更新 | 后台检查稳定版，可自动下载 ISO 并校验 SHA-256 |

## 桌面预览

![AIPE 中文 GNOME 桌面与 DeepSeek Harness Linux 桌面应用](docs/assets/aipe-desktop.png)

1920×1080 的 QEMU 实拍。DeepSeek Harness 随 GNOME 启动，并固定在 Dock。

## 文档

- **使用** · 制作启动 U 盘、维修模式、磁盘工具、无人值守安装和更新。[用户指南](docs/user-guide.md)
- **开发与验收** · 构建 ISO、预览桌面、发布稳定版，以及复现三个启动故障。[构建与发布](docs/build-and-release.md) · [Linux MVP 复现](docs/linux-mvp-reproduction.md)
- **演进规划与架构** · 当前商业化与 Agent-First 演进规划，以及早期立项设计归档。[演进规划](docs/roadmap.md) · [早期设计归档](docs/archive/architecture.md)
