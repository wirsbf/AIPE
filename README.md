# AIPE · AI 自动修复系统 U 盘

AIPE 计划以 Debian Live 为底座，为 Linux 和 Windows 提供离线诊断和启动修复。设计流程从只读采集开始，在 QEMU 写时复制快照中试修并验证。真实磁盘写入须经用户审批，并在写入前备份。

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

当前仓库包含设计文档和目录骨架。各模块的实现与构建流程待开发。
