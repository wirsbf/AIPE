# AIPE · AI 自动修复系统 U 盘

AIPE 计划以 Debian Live 为底座，为 Linux 和 Windows 提供离线诊断和启动修复。设计流程从只读采集开始，在 QEMU 写时复制快照中试修并验证。真实磁盘写入须经用户审批，并在写入前备份。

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

开发时可在宿主机运行 `./qemu-sandbox/fstab_mvp.py build/fstab-fixture.qcow2 build/fstab-direct`，保留每次启动的日志、`fstab.diff` 和 `base.sha256`。

### GRUB 指向不存在的内核

测试镜像的 `/boot/grub/grub.cfg` 指向不存在的内核，GRUB 在 Linux 启动前报 `file … not found`。试修读取 `/boot` 中的文件名和 GRUB 配置里的 initrd 引用，找到唯一匹配的内核路径后，只在增量盘里替换错误的 `linux` 条目。验收覆盖 Debian 13 的 UEFI 单盘测试镜像。

```sh
./iso-builder/build-iso.sh build/grub-live
./test-fixtures/prepare-linux-fixture.py --case grub build/grub-fixture.qcow2
./test-fixtures/run-live-demo.py --case grub build/grub-live/aipe-live-amd64.iso build/grub-fixture.qcow2 build/grub-live-demo.log
```

端到端通过时，串口日志包含 `AIPE_GRUB_MVP_PASS` 和 `AIPE_LIVE_DEMO_PASS`。重复验证时可复用测试镜像，并为串口日志指定新文件名。开发时可在宿主机运行 `./qemu-sandbox/linux_mvp.py --case grub build/grub-fixture.qcow2 build/grub-direct`，保留每次启动的日志、`grub.cfg.diff` 和 `base.sha256`。

### initramfs 找不到根分区

这份 Debian 13 UEFI 测试镜像在 GRUB 的内核参数里引用一个不存在的 `root=PARTUUID`。Linux 内核能加载，随后 initramfs 因找不到根分区进入救援 shell。试修以 GPT 的分区标识和 `fstab` 的根挂载记录为证据，仅在增量盘中替换错误的内核参数。

```sh
./test-fixtures/prepare-linux-fixture.py --case initramfs build/initramfs-fixture.qcow2
./qemu-sandbox/linux_mvp.py --case initramfs build/initramfs-fixture.qcow2 build/initramfs-direct
```

用例独立验证首次启动的 initramfs 报错、修复后启动到 `multi-user.target`、换回新增量盘后再次出现报错，以及基础镜像的前后 SHA-256。上面的命令使用确定性试修。

## GNOME 工作台预览

Live 系统默认使用简体中文（`zh_CN.UTF-8`）。GNOME 版登录后打开 AIPE 工作台，并在底部 Dock 固定 DeepSeek Harness。选择 QCOW2 测试镜像后，可以用内置规则离线诊断和试修，也可以用本地 Qwen3 或 DeepSeek 进行 Agent 验证。工作台展示故障复现、增量盘试修、二次启动及基础镜像校验。预览器通过只读共享提供测试镜像和本地模型。

GNOME 默认启用 Rime 中州韵的「明月拼音·简化字」，候选词横排，启动时为英文状态。轻按任一 `Shift` 切换中英文。切到中文后输入 `nihao` 并按空格可提交「你好」。拼音可离线使用，独立的美式键盘输入源也可通过顶部菜单选择。

GNOME 版默认使用 AIPE 深色壁纸，工作台有独立的圆角图标。在当前 GNOME 会话中，可导出 GTK 与 Shell 主题、图标、光标和 Dash to Dock 外观。导出需要 GTK 4 的 Python GI 绑定。图标导出包含主题继承项及符号链接所引用的配套主题。Live 的终端和 Harness 启动器复用本机已安装的 Ghostty 和 DeepSeek Harness 图标。导出目录保存在本地 `build/` 下。省略 `AIPE_GNOME_PROFILE` 时使用默认图标主题和 Dock 外观。

```sh
./iso-builder/export-gnome-profile.py build/gnome-profile
AIPE_DESKTOP=gnome AIPE_GNOME_PROFILE=build/gnome-profile \
    ./iso-builder/build-iso.sh build/gnome-live
```

### 运行三个 Linux Agent 用例

先按上面的步骤准备三个测试镜像及 GNOME Live ISO。选用本地 Qwen3 或 DeepSeek 后，工作台会向模型提供本次故障的串口证据，并为每个用例开放一项只读诊断工具和一项受控试修工具。

| 用例 | 只读诊断 | 增量盘试修 |
| --- | --- | --- |
| `fstab` 必需挂载缺失 | `inspect_fstab_mount` 读取失败的挂载项，并核对所引用的 UUID 是否存在 | `repair_fstab_mount_in_overlay` 按当前策略处理模型指定的测试挂载项 |
| GRUB 内核路径错误 | `inspect_grub_kernel` 查找与配置中的 initrd 唯一匹配的已安装内核 | `repair_grub_kernel_in_overlay` 写入模型提交的内核路径 |
| initramfs 找不到根分区 | `inspect_root_partition` 核对启动参数、GPT 分区和 `fstab` 根挂载记录 | `repair_root_in_overlay` 写入模型提交的 GPT PARTUUID |

只读检查通过后，Agent 才能调用试修工具，该工具只接受检查确认的目标值。执行器再次核对模型参数，只在本轮 QEMU 增量盘中写入。工具调用及结果保存在“Agent 记录”和结果目录的 `agent.jsonl`。工作台只有在工具调用完成、QEMU 验证修复后的启动、全新增量盘复现原故障、基础镜像哈希一致后，才显示验证通过。启动验收标记为 `AIPE_AGENT_BOOT_VERIFIED`。

```sh
./test-fixtures/prepare-agent-model.py build/agent-model
./test-fixtures/launch-workbench.py --initramfs build/initramfs-fixture.qcow2 \
    --model-dir build/agent-model build/gnome-live/aipe-live-amd64.iso \
    build/grub-fixture.qcow2 build/fstab-fixture.qcow2 build/gnome-agent-preview
```

准备脚本校验固定版本的 llama.cpp CPU 运行时和 Qwen3 1.7B Q4_K_M 的 SHA-256。运行时与模型通过只读共享传入虚拟机，模型服务只监听 Live 系统内的 `127.0.0.1:8091`。进入工作台后逐项选择并运行，查看每次的“Agent 记录”和“修复差异”。

命令行可在 `linux_mvp.py` 上为 `--case fstab`、`--case grub` 或 `--case initramfs` 加上 `--agent`。调用前需启动支持工具调用的 OpenAI 兼容模型服务。默认地址为 `http://127.0.0.1:8091/v1`，模型名为 `aipe-qwen3`，可通过 `AIPE_AGENT_BASE_URL`、`AIPE_AGENT_MODEL` 和 `AIPE_AGENT_API_KEY` 配置。省略 `--agent` 可独立运行确定性试修。

QEMU 预览使用 1920×1080。普通预览分配 6 GiB 内存，加载本地模型时分配 8 GiB。镜像构建需要与命令行版相同的 Docker 工具链。工作台的每次运行会将结果保存在 Live 会话的 `~/.local/state/aipe/`，可通过“打开结果目录”查看。

### U 盘预览、联网和 DeepSeek

GNOME 版包含 NetworkManager、WPA supplicant、常用无线固件和 Chromium。在 GNOME 的网络设置中可选择 Wi-Fi。实际可用的网卡取决于 Linux 驱动和设备固件。

```sh
./test-fixtures/launch-workbench.py --usb-boot --network \
    --initramfs build/initramfs-fixture.qcow2 build/gnome-live/aipe-live-amd64.iso \
    build/grub-fixture.qcow2 build/fstab-fixture.qcow2 build/gnome-usb-preview
```

该命令让 QEMU 从只读虚拟 U 盘启动，并通过 QEMU NAT 联网。系统内的测试镜像仍通过只读共享提供，修复仅在增量盘上执行。默认预览命令使用虚拟光驱并关闭网络。

在 GNOME 应用菜单打开 Chromium，或启动官方 DeepSeek Harness。Harness 也可通过 `dsh web` 启动，网页服务监听本机。界面默认使用简体中文，新会话默认选择「维修模式」，语言和模式可在 Harness 中切换。模型和工作区也可在其 Web UI 中配置。[DeepSeek Harness 使用指南](https://deepseek-harness.github.io/deepseek-harness/en/guide/quickstart)

维修模式用中文分析 Linux 启动证据。`inspect_linux_boot_failure` 通过 QEMU 复现故障，并读取镜像配置来识别故障和列出适用策略。用户要求试修时，`verify_linux_boot_repair` 将选定策略应用到独立增量盘，验证二次启动和基础镜像 SHA-256。结果保存在 `~/.local/state/aipe/harness-*`。

工作台的「自动诊断与试修」在选定 QCOW2 后从串口和镜像配置识别故障。当前覆盖 `/mnt` 或 `/media` 下找不到 UUID 的挂载项、GRUB 引用丢失的内核文件，以及 initramfs 的根分区 PARTUUID 不匹配。可用策略包括加 `nofail`、注释故障挂载项、恢复内核路径、重生成 GRUB 配置、修正根分区参数和重建匹配内核的 initramfs。用例依赖 Debian 13 UEFI 单盘与当前支持的根分区布局。

```sh
./qemu-sandbox/linux_mvp.py --case auto --inspect-only build/grub-fixture.qcow2 build/grub-diagnosis
./qemu-sandbox/linux_mvp.py --case auto --strategy regenerate-grub build/grub-fixture.qcow2 build/grub-trial
```

GNOME Live 启动后关闭桌面自动挂载，并对常见本地块设备启用内核只读标志。通过文件管理器挂载时，UDisks 使用只读选项，ext3 和 ext4 跳过日志回放。镜像内置 `ntfs-3g`，可以只读打开 NTFS 卷和读取文件。QEMU 的基础镜像通过只读共享提供。

Dock 中的「磁盘」可查看设备和分区，应用菜单中的「系统监视器」可查看进程和资源。终端包含按需运行的 `smartctl`、TestDisk、PhotoRec，以及 ext、FAT、exFAT、Btrfs 和 XFS 的检查工具。

AIPE 工作台可选择“DeepSeek 云端”，在密码框输入 API Key 后运行用例。此模式使用 DeepSeek 的工具调用接口，Key 随本轮进程传入，保留在当前工作台会话的内存中。工作台的 `agent.jsonl` 记录模型与工具结果。本地 Qwen3 仍可按前面的只读模型共享方式启动。

[Linux MVP 复现步骤](docs/linux-mvp-reproduction.md)涵盖三个自动试修用例、NTFS 只读验收、中文输入和桌面外观。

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
| [`desktop/`](desktop/) | GNOME Live 的 Linux 沙盒验证工作台 |
| [`agent-core/`](agent-core/) | 在线与离线推理路由、上下文编排和 OCR |
| [`mcp-tools/`](mcp-tools/) | 只读诊断、沙盒试修和审批后写入工具 |
| [`qemu-sandbox/`](qemu-sandbox/) | 写时复制快照、QMP 遥测和 noVNC 桥接 |
| [`web-ui/`](web-ui/) | 双栏诊断工作台和审批界面 |
| [`test-fixtures/`](test-fixtures/) | 故障靶盘生成脚本与端到端回归测试 |
