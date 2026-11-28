# AIPE · AI 自动修复系统 U 盘

AIPE 计划以 Debian Live 为底座，为 Linux 和 Windows 提供离线诊断和启动修复。设计流程从只读采集开始，在 QEMU 写时复制快照中试修并验证。真实磁盘写入须经用户审批，并在写入前备份。

## Linux MVP

当前实现覆盖 Debian 13 UEFI 测试镜像中一条指向不存在 UUID 的 `fstab` 必须挂载项。程序先用一份增量镜像复现 `emergency.target`，然后在另一份增量镜像中注释这条测试项，并验证系统到达 `multi-user.target`。最后从基础镜像重新创建增量盘，确认故障仍可复现，并比较基础镜像的前后 SHA-256。

在 amd64 Linux 上准备 Docker、Python 3.11+、curl、`guestfish`、QEMU 和 OVMF。ISO 在 Docker 容器内构建，构建阶段需要特权容器运行 `live-build`。以下命令从仓库根目录运行。

```sh
./iso-builder/build-iso.sh
./test-fixtures/prepare-fstab-fixture.py build/fstab-fixture.qcow2
./test-fixtures/run-live-demo.py build/aipe-live-amd64.iso build/fstab-fixture.qcow2 build/live-demo.log
```

第三步需要宿主机 KVM，从 UEFI 启动 ISO，通过只读共享传入测试镜像，随后在 Debian Live 内运行 QEMU 验证。测试成功时，串口日志以 `AIPE_LIVE_DEMO_PASS` 标记结果。重复验证时可复用测试镜像，并为串口日志指定新文件名。

构建默认使用 `debian:trixie-slim`。如需复用本机已有的 Debian 13 容器镜像，可通过 `AIPE_BUILDER_BASE` 指定。可用 `AIPE_BUILD_CACHE` 指定专用 Docker 卷，复用 `live-build` 下载缓存。

开发时也可以在宿主机直接运行同样的测试，保留每次启动的日志、`fstab.diff` 和 `base.sha256`。

```sh
./qemu-sandbox/fstab_mvp.py build/fstab-fixture.qcow2 build/fstab-direct
```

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
| [`agent-core/`](agent-core/) | 在线与离线推理路由、上下文编排和 OCR |
| [`mcp-tools/`](mcp-tools/) | 只读诊断、沙盒试修和审批后写入工具 |
| [`qemu-sandbox/`](qemu-sandbox/) | 写时复制快照、QMP 遥测和 noVNC 桥接 |
| [`web-ui/`](web-ui/) | 双栏诊断工作台和审批界面 |
| [`test-fixtures/`](test-fixtures/) | 故障靶盘生成脚本与端到端回归测试 |
