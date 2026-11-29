# AI 自动修复系统 U 盘 — 总览与主架构设计（Master）

[Notion 原文](https://app.notion.com/p/426a1570caad81c08f23e7ce36c55216)

> 本页和下列模块文档保留立项阶段设计。当前交付的功能与使用方式见 [README](../README.md)，当前构建与验收流程见 [构建与发布](build-and-release.md) 和 [Linux MVP 复现](linux-mvp-reproduction.md)。

> 本文档为主从架构（Master-Detail）中的主文档，涵盖执行摘要、全局安全红线、端到端技术栈与分阶段 MVP 路线图。各模块详细实现见下方子文档。

## 一、执行摘要（Executive Summary）

本项目旨在打造一根同时支持 Linux 与 Windows 故障排查的“可启动 AI 系统修复 U 盘”。系统以高硬件兼容性的轻量 Linux Live 桌面（Debian Live + XFCE）为统一底座，内嵌浏览器、常用救援工具包与 DeepSeek Agent Harness（支持断网自动回退至本地小模型）。

系统核心创新机制为 **“Live 内 QEMU 沙盒试开机”闭环**：在不反复重启物理主机、不破坏物理硬盘的前提下，通过 QEMU 挂载物理盘内存只读快照捕获真实开机报错、完成沙盒试修与二次试开机验机，最终经由用户在 GUI 界面显式审批后再安全落盘至物理真机。

行业参考与技术脉络包含社区开源原型 [ai-repair-usb](https://github.com/zangxin75/ai-repair-usb) 与 [Lifeline](https://github.com/techbysakh963/Lifeline)，以及微软在 Windows 11 中引入的 [Quick Machine Recovery](https://learn.microsoft.com/en-us/windows/configuration/quick-machine-recovery/) 架构理念。

## 二、文档索引（Master-Detail Index）

| 模块文档 | 核心职责 | 适用阶段 |
| --- | --- | --- |
| [01_Live镜像构建与全硬件兼容方案](01-live-image.md) | Debian live-build 底座构建、Backports 新内核、Secure Boot 签名链、全量 Wi-Fi/VMD 固件、GRUB 安全图形模式、持久化分区与真机验收矩阵 | 镜像工程与硬件适配 |
| [02_QEMU沙盒试开机与Windows防假蓝屏引擎](02-qemu-sandbox.md) | 物理盘只读内存快照、Intel VMD 注册表临时修补、OVMF/VGA/Hyper-V 防假阳性蓝屏配置、串口与 QMP 截屏遥测、沙盒试修验机状态机 | 核心诊断与虚拟化引擎 |
| [03_DeepSeek_Harness工具集与GUI工作台实现](03-harness-and-gui.md) | DeepSeek API/本地双模推理与 OCR 桥接、三级风险权限 MCP 工具集、XFCE+Web/noVNC 双栏工作台、审批卡片与 QEMU 热调试工作流 | AI Agent 与前端交互开发 |

## 三、全局设计约束与安全红线

- **物理盘只读优先与零并发挂载**：初始诊断阶段所有物理分区一律以只读（`ro`）模式挂载。启动 QEMU 沙盒试开机前，必须彻底卸载物理盘全部分区。所有试开机与临时修补仅在 `/dev/shm` 内存 `qcow2` Overlay 快照中执行。
- **禁止裸露 root Shell 权限**：AI Agent 禁止直接执行未受控的任意 Shell 命令，仅能通过预定义的 MCP（Model Context Protocol）工具集交互。任何涉及物理盘写入、分区表修改、注册表或 Bootloader 改写的操作，必须自动生成物理备份并触发 GUI 审批卡片，由人工显式确认后方可落盘。
- **硬件兼容基线与安全降级**：必须复用 Debian 官方签名内核以保障 Secure Boot 兼容性；打包全量 `non-free-firmware` 与主流手机 USB 共享网络驱动；在 Bootloader 层提供 `nomodeset` 安全图形模式与纯 TUI 命令行终端作为兜底方案。
- **跨平台分工边界**：Linux Live 底座承担 100% Linux 系统修复与约 80% Windows 离线诊断与注册表/引导修复；其余强依赖微软原生工具（如 DISM、`bcdboot`、`chkdsk`）的深度损坏场景，通过同一 Ventoy U 盘并置轻量 WinPE 承接。
- **体积与内存红线**：Live 主系统镜像（SquashFS）体积控制在 1.8–2.5 GB，系统开机常驻内存占用 ≤ 1.5 GB；离线小模型（4B–8B GGUF 格式）存放于 U 盘独立数据分区按需加载，严禁打包进 Live 主镜像。

## 四、端到端总体技术栈与运行闭环

### 核心技术栈架构

- **底座层**：Debian Live（Bookworm/Testing）+ XFCE4 桌面 + Debian Backports 内核 + 官方 Shim/GRUB（Secure Boot）。
- **虚拟化与探针层**：QEMU/KVM + OVMF（UEFI 固件）+ QMP（QEMU Machine Protocol）+ Tesseract OCR + `smartctl` / `nvme-cli`。
- **AI 推理层**：DeepSeek API（在线大模型）+ `llama.cpp`（离线 4B–8B GGUF）+ Custom MCP Server。
- **GUI 交互层**：Chromium（Kiosk/App 模式）+ Web/noVNC + Python FastAPI/WebSocket 后端。

### 端到端 6 步运行闭环

1. **启动与联网**：U 盘引导启动进入 Live 系统，自动完成硬件识别与网络初始化（Wi-Fi / 有线 / 手机 USB 共享）。
2. **确定性体检**：运行硬件与系统探针，只读挂载物理盘，收集 SMART、分区表、Boot 配置文件及系统日志。
3. **沙盒试开机**：卸载物理盘，建立 `/dev/shm` 内存快照，启动 QEMU 沙盒试开机，通过串口与 QMP 截屏（结合 OCR）捕获真实崩溃报错。
4. **AI 诊断与试修**：DeepSeek Harness 分析错误上下文，调用 MCP 工具在内存快照中实施针对性修复。
5. **二次验机**：在沙盒中二次启动系统，确认开机流程恢复正常（无 Panic / 无 BSOD / 正常进入登录界面）。
6. **审批落盘**：系统生成差异比对报告与风险说明，弹出 GUI 审批卡片；人工确认后，系统自动创建物理备份并将修改写入物理盘。

## 五、分阶段 MVP 落地路线图

| 迭代阶段 | 目标与核心交付物 | 关键验证指标 |
| --- | --- | --- |
| **Phase 1（第 1 周）** 底座与热调试 | 完成 Debian `live-build` 基础镜像打包（XFCE + Chromium + QEMU/OVMF + 全量固件）；搭建宿主机 QEMU+`qcow2` 故障靶盘热调试环境 | 镜像顺利启动，打通 Secure Boot 与基础硬件驱动；宿主机能稳定复现靶盘故障 |
| **Phase 2（第 2 周）** Linux 诊断修复闭环 | 实现确定性探针工具；接入 DeepSeek Harness API；完成三级权限 MCP 工具集开发；跑通 Linux `fstab`/GRUB/内核故障的沙盒试修与真实落盘 | Agent 能独立识别 Linux 常见启动项故障，并在内存快照内完成修复与验证 |
| **Phase 3（第 3 周）** Windows 试开机与 GUI | 落地 Windows 防假蓝屏引擎（Intel VMD 注册表快照修补、QMP 截屏 + OCR 识别 BSOD 错误码）；完成 noVNC 双栏工作台与审批卡片 UI | 实现 Windows 系统沙盒无假阳性开机，精准捕获 BSOD 码，双栏 UI 交互流畅 |
| **Phase 4（第 4 周）** 持久化与真机验收 | 打通 U 盘持久化分区（用户配置与日志保存）；接入 4B–8B 本地模型断网兜底；配置 Ventoy+WinPE 双引导；完成 5 类典型物理真机兼容性测试 | 断网下可自动降级至本地模型；通过全量真机测试矩阵，无破坏物理盘数据事故 |

## 六、详细模块子文档

- [01\_Live镜像构建与全硬件兼容方案](01-live-image.md)

- [02\_QEMU沙盒试开机与Windows防假蓝屏引擎](02-qemu-sandbox.md)

- [03\_DeepSeek\_Harness工具集与GUI工作台实现](03-harness-and-gui.md)
