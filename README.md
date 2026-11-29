# AIPE · AI 系统救援 U 盘

AIPE 是基于 Debian 13 Live 的中文 GNOME 救援环境。官方 DeepSeek Harness 读取启动证据，由 Agent 判断故障和选择修复动作。QEMU 用独立增量盘试修并验证二次启动。

## 快速开始

1. 准备用于 UEFI 启动的 AIPE 混合 ISO。从当前源码构建的镜像包含 GPT 和 EFI 系统分区。已发布的 `v0.1.0` 使用的是光盘引导布局。[GitHub Releases](https://github.com/wirsbf/AIPE/releases) · [构建说明](docs/build-and-release.md)
2. 将 ISO 原样写入 U 盘，重启时在启动菜单选择 U 盘的 UEFI 启动项。[制盘步骤](docs/user-guide.md#制作启动-u-盘)
3. 联网后，在自动打开的 DeepSeek Harness「维修模式」中登录或配置 DeepSeek API Key。按 `F11` 退出浏览器全屏查看桌面和 Dock。[使用说明](docs/user-guide.md)

## 当前能力

| 功能 | 当前范围 |
| --- | --- |
| 启动诊断与试修 | Debian 13 UEFI 单盘 QCOW2，覆盖 `fstab` 挂载失败、GRUB 内核路径错误和 initramfs 找不到根分区 |
| 磁盘与数据救援 | 默认只读访问磁盘，支持读取 NTFS，内置 GParted、Clonezilla、GNU ddrescue、TestDisk 和 PhotoRec |
| 无人值守安装 | Agent 编排 Debian 13 或 Windows 11 安装，写入新建的 QEMU 虚拟磁盘 |
| AIPE 更新 | 后台检查稳定版，可自动下载 ISO 并校验 SHA-256 |

## 桌面预览

![AIPE 中文 GNOME 桌面、DeepSeek Harness 维修模式和应用 Dock](docs/assets/aipe-desktop.png)

1920×1080 的 QEMU 实拍，展示 GNOME 桌面和 Dock。

## 文档

- **使用** · 制作启动 U 盘、维修模式、磁盘工具、无人值守安装和更新。[用户指南](docs/user-guide.md)
- **开发与验收** · 构建 ISO、预览桌面、发布稳定版，以及复现三个启动故障。[构建与发布](docs/build-and-release.md) · [Linux MVP 复现](docs/linux-mvp-reproduction.md)
- **架构设计** · 立项阶段的 Notion 设计总览和分模块方案。[架构设计归档](docs/architecture.md)
