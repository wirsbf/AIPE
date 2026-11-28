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

GNOME Live 版登录后打开 AIPE 工作台。选择故障用例并点击“运行 Agent 验证”，即可查看故障复现、模型诊断、增量盘试修、二次启动及基础镜像校验。预览器通过只读共享提供测试镜像和本地模型。也可以从工作台里选择已有的 `qcow2` 测试镜像。

在当前 GNOME 会话中，可导出 GTK 与 Shell 主题、图标、光标和 Dash to Dock 的外观设置。导出目录保存在本地 `build/` 下。省略 `AIPE_GNOME_PROFILE` 可以构建 Debian 默认外观的 GNOME 版。

```sh
./iso-builder/export-gnome-profile.py build/gnome-profile
AIPE_DESKTOP=gnome AIPE_GNOME_PROFILE=build/gnome-profile \
    ./iso-builder/build-iso.sh build/gnome-live
```

### 运行三个 Linux Agent 用例

先按上面的步骤准备三个测试镜像及 GNOME Live ISO。工作台会向模型提供本次故障的串口证据，并为每个用例开放一项只读诊断工具和一项受控试修工具。

| 用例 | 只读诊断 | 增量盘试修 |
| --- | --- | --- |
| `fstab` 必需挂载缺失 | `inspect_fstab_mount` 读取失败的挂载项，并核对所引用的 UUID 是否存在 | `disable_fstab_mount_in_overlay` 注释模型指定的测试挂载项 |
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
