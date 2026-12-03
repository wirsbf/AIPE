# AIPE 用户指南

[返回 README](../README.md)

## 制作启动 U 盘

1. 准备包含 GPT 和 EFI 系统分区的 `aipe-live-amd64.iso`。当前源码可构建此布局。已有的 `v0.1.0` 发布附件使用光盘引导布局。下载 Release 附件后，可用 `sha256sum` 对照发布记录里的 SHA-256。[GitHub Releases](https://github.com/wirsbf/AIPE/releases) · [从源码构建](build-and-release.md)
2. 确认目标 U 盘的型号和容量。镜像写入会覆盖盘上的现有分区。Linux 在 GNOME「磁盘」里选择 U 盘和「恢复磁盘映像」。Windows 可以使用 Etcher，或在 Rufus 提供模式选择时使用 DD 模式。
3. **推荐（系统与可写应用/数据分离双分区）**：在 Linux 宿主机可使用 [tools/aipe-usb.py](../tools/aipe-usb.py) 一键制盘，为 U 盘前端写入只读系统底座并预留 3 GiB 升级槽位，同时将剩余容量建为第 3 分区 `ext4`（`LABEL=persistence`，`PARTLABEL=AIPE_PERSIST`）：
   - 首次制盘：`sudo python3 tools/aipe-usb.py install aipe-live-amd64.iso /dev/sdX`
   - 仅升级系统底座（保留 WorkBuddy、`/opt/aipe/deepseek-harness`、`~/.dsh` 与 `/mnt/aipe-usb` 数据）：`sudo python3 tools/aipe-usb.py upgrade-base new-aipe.iso /dev/sdX`
   - 仅更新外部应用/WorkBuddy/工具（不重刷系统 ISO）：`sudo python3 tools/aipe-usb.py upgrade-apps /dev/sdX --dsh-dir ... --workbuddy-deb ...`
4. 写入结束后，从电脑的启动菜单选择 U 盘的 UEFI 启动项。选择 **「AIPE Live (Persistence)」** 可在只读系统底座与目标磁盘 `RO=1` 隔离不变的前提下，读写 U 盘第 3 分区上的 `/home`、`/opt`、Wi-Fi 配置及大容量工作区 `/mnt/aipe-usb`。

## 桌面和输入法

GNOME 使用简体中文。登录后自动打开 DeepSeek Harness 桌面应用，Dock 也可重新打开它。点击 Dock 中的「**AIPE 扫码快传**」（或终端运行 `aipe-clip --cli`）可在局域网或手机 USB 共享网络下生成一次性随机口令二维码，让手机扫码直接把 API Key、BitLocker 恢复密钥写入剪贴板或生成 `0600` 本地密钥文件，也能反向把诊断报告带回手机。Chromium 可从应用列表单独启动。可以使用 NetworkManager 连接有线网或 Wi-Fi，无线网卡能否使用取决于对应驱动和固件。

桌面默认启用 Rime「明月拼音·简化字」，初始为英文。轻按任一 `Shift` 切换中英文，候选词横排。切到中文后输入 `nihao`，按空格提交「你好」。

## 诊断并试修启动故障

联网后，在 Harness 登录或配置 DeepSeek API Key，再选择模型和工作区。新会话默认使用中文「维修模式」。[DeepSeek Harness 快速开始](https://deepseek-harness.github.io/deepseek-harness/en/guide/quickstart)

提供一个独立 QCOW2 文件的绝对路径。在包含测试样本的 QEMU 预览中，也可以使用 `fstab`、`grub` 或 `initramfs`。例如在对话中输入下面的请求。

> 检查 `/media/user/RESCUE/debian.qcow2` 的启动失败。请根据证据判断原因，在 QEMU 增量盘上试修并验证二次启动。

已验收的布局为 Debian 13 UEFI 单盘，根分区是第一分区上的 ext4。试修覆盖必需挂载项引用不存在的 UUID、GRUB 引用不存在的内核路径，以及内核参数中的根分区标识错误。试修日志、配置差异和基础镜像哈希保存在 `~/.local/state/aipe/`。

## 查看磁盘与抢救数据

GNOME Live 关闭桌面自动挂载，并对常见本地块设备设置内核只读标志。文件管理器使用只读挂载，ext3 和 ext4 跳过日志回放。可通过内置 `ntfs-3g` 读取 NTFS 文件。

从应用列表打开「PE 维护工具」。Clonezilla、TestDisk 和 PhotoRec 会在终端窗口中运行。

| 用途 | 常用工具 |
| --- | --- |
| 分区和磁盘映像 | GNOME「磁盘」、GParted、Clonezilla、`gdisk`、`gpart`、`partclone` |
| 数据恢复和备份 | TestDisk、PhotoRec、GNU ddrescue、ddrescueview（查看抢救进度）、Grsync、磁盘空间分析器 |
| 磁盘和硬件诊断 | GSmartControl、`smartctl`、`nvme`、Hardinfo2、`lshw`、`memtester`、GNOME「日志」和「系统监视器」 |
| 低层查看和网络 | GHex、`efibootmgr`、NetworkManager 连接编辑器、`dig`、`ethtool`、`traceroute`、`tcpdump` |

终端还提供 ext、FAT、exFAT、Btrfs 和 XFS 检查工具。做磁盘试修时，建议先复制出镜像，在独立增量盘上验证。

## 无人值守安装到 QEMU 虚拟磁盘

在「维修模式」中告诉 Agent 安装介质、输出目录和本地密码文件路径。

> 请用 `/media/user/RESCUE/debian-13-amd64-netinst.iso` 无人值守安装 Debian，输出到 `/home/user/debian-vm`，使用 `/home/user/.config/aipe/vm-password` 里的新虚拟机密码。请跟进安装结果。

Agent 检查 ISO，核对安装参数并启动任务，然后用任务编号跟进。密码和可选的 Windows 产品密钥由安装工具直接从本地读取。凭据文件须归当前用户所有，且仅当前用户可访问，例如权限 `0600`。

| 安装介质 | 使用条件 |
| --- | --- |
| Debian 13 amd64 netinst | 使用 preseed，需要联网。可通过安装串口的完成信号查看结果。 |
| 官方 Windows 11 英文 x64 ISO | 使用 UEFI、Secure Boot、虚拟 TPM 2.0 和 `Autounattend.xml`。可提供版本索引，也可让 Agent 查询只读挂载后的 `sources/install.wim` 或 `sources/install.esd`。可通过安装画面识别查看进度。 |

输出目录须为新的可写路径，并有足够空间。请保留 `system.qcow2`、固件变量和 Windows 的 TPM 状态。安装介质以只读方式连接。安装需要 KVM，在 QEMU 预览里面再启动来宾时还需要嵌套虚拟化，Debian 来宾使用 4 GiB，Windows 来宾使用 8 GiB。

- **外置可选插件**：`/opt/aipe/plugins/` 预置标准 DSH 插件压缩包（如 `dsh-ccsub.tgz`），默认不随基础核心写死启用；持久化 U 盘模式下可通过以下命令按需离线安装、升级或卸载，并自动持久化到第 3 分区：

```bash
# 安装 / 启用 Claude Subscription (dsh-ccsub) 插件
dsh plugin --profile desktop add /opt/aipe/plugins/dsh-ccsub.tgz

# 卸载插件
dsh plugin --profile desktop remove dsh-ccsub
```

> 启用 `dsh-ccsub` 后若尚未登录 Claude 订阅或代理未就绪，模型选择器会自动跳过 `Claude Subscription` 模型分组，不会阻塞或影响 DeepSeek 等其他模型。

## 更新 AIPE

GNOME 登录后会在后台检查稳定版。在应用菜单打开「AIPE 更新」，可立即检查，也可设定可写的自动下载目录。私有仓库需要有权访问 `wirsbf/AIPE` 且具备 `Contents: Read` 权限的本地 GitHub 令牌。普通 Live 会话重启后需要重新设置令牌和下载目录。

更新器核对下载大小和发布记录中的 SHA-256，在持久化模式下默认保存至 `/mnt/aipe-usb/isos/`。点击「用已下载 ISO 自升级并重启」或「选本地 ISO 自升级…」，系统会校验并把更新暂存至第 3 分区 `.aipe-upgrade/`；下次启动时在挂载 `squashfs` 之前由 `initramfs` 自动无损刷入新系统底座并保留全部第 3 分区数据与配置。
