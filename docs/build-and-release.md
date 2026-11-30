# 构建与发布

[返回 README](../README.md) · [Linux MVP 复现](linux-mvp-reproduction.md)

## 环境和构建

在 amd64 Linux 宿主机上准备 Docker，构建需要运行特权容器。故障复现和桌面预览还需要 Python 3.11+、curl、`guestfish`、QEMU、KVM、OVMF 和对应测试镜像。以下命令从仓库根目录执行，产物放在 `build/`。

```sh
# GNOME 桌面和 DeepSeek Harness
AIPE_DESKTOP=gnome ./iso-builder/build-iso.sh build/gnome-live

# 开发用控制台版
./iso-builder/build-iso.sh build/console-live
```

构建产物名均为 `aipe-live-amd64.iso`。构建默认使用 `debian:trixie-slim`。可用 `AIPE_BUILDER_BASE` 指定本地 Debian 13 容器镜像，用 `AIPE_BUILD_CACHE` 指定 Docker 卷复用下载缓存。

GNOME 构建会从固定的 DeepSeek 官方源码提交构建 Harness Linux amd64 桌面应用，当前源码版本为 `0.2.3-alpha.3`。构建会应用 AIPE 的 Linux 打包补丁，并使用官方工作区锁文件安装依赖。桌面应用随 AIPE ISO 更新。[源码提交](https://github.com/deepseek-ai/deepseek-harness/commit/841f76d3c51966375ebed9b25512eb4ac02079)

如果宿主机通过监听在本机回环地址的 HTTPS 代理下载依赖，可设置 `HTTPS_PROXY` 和 `AIPE_DOCKER_BUILD_NETWORK=host`。

## 验证 UEFI 混合 ISO

标准构建保留 El Torito UEFI 光盘引导，并提供 GPT 中可识别的 ISO9660 数据分区和 EFI 系统分区。镜像可以作为虚拟光盘使用，也可以通过镜像工具原样写入 U 盘。[实体 U 盘制盘步骤](user-guide.md#制作启动-u-盘)

以下布局检查需要宿主机的 `xorriso` 和 `fdisk` 套件。

```sh
iso=build/gnome-live/aipe-live-amd64.iso
xorriso -indev "$iso" -report_el_torito plain
sfdisk --verify "$iso"
fdisk -l "$iso"
```

检查 El Torito 输出包含 `UEFI`，分区表为 GPT 并列出 `EFI System`。用 QEMU 检查只读虚拟 U 盘引导、1920×1080 显示、Harness 桌面应用和「PE 维护工具」入口。[QEMU 虚拟 U 盘预览](linux-mvp-reproduction.md#live-桌面中文输入和维修模式)

## 本地桌面外观

可选择导出本机图标、主题和 Dock 设置。导出工具依赖 GTK 4 的 Python GI 绑定，导出的配置保存在本地 `build/`。

```sh
./iso-builder/export-gnome-profile.py build/gnome-profile
AIPE_DESKTOP=gnome AIPE_GNOME_PROFILE=build/gnome-profile \
    ./iso-builder/build-iso.sh build/gnome-live-themed
```

## GitHub Releases

推送形如 `v0.1.1` 的稳定版标签会触发 GitHub Actions。工作流构建对应标签的 GNOME ISO，核对 UEFI 光盘引导、GPT、EFI 分区、镜像内版本、附件大小和 SHA-256，再发布 `aipe-live-amd64.iso`。ISO 作为 Release 附件保存。[构建工作流](../.github/workflows/build-iso.yml)

可以手动运行工作流做构建和校验，也可以填入 `release_tag` 重试已有标签的发布。没有稳定版标签的开发构建默认使用 `0.0.0`，本地也可显式设定版本。

```sh
AIPE_VERSION=0.1.1 AIPE_DESKTOP=gnome ./iso-builder/build-iso.sh build/release-v0.1.1
```
