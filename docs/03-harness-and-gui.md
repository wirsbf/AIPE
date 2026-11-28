# 03\_DeepSeek\_Harness工具集与GUI工作台实现

[Notion 原文](https://app.notion.com/p/426a1570caad81b7afc3c0f86bb4d643)

返回主文档：[AI 自动修复系统 U 盘 — 总览与主架构设计（Master）](architecture.md)

本文保留项目初始设计。当前 Linux MVP 由官方 DeepSeek Harness 负责诊断与修复编排，实际入口和验收步骤见 [Linux MVP 复现步骤](linux-mvp-reproduction.md)。

## 一、模型与 Harness 架构设计

### 1. 双模推理路由

- **云端主脑（默认）**：通过 OpenAI 兼容协议接入 DeepSeek API（可一键切换其他云端模型），支持 SSE 流式输出与多轮 Tool Calling，负责深度日志推理与修复方案编排。
- **离线兜底（断网模式）**：当目标机无 Wi-Fi 且未接入手机 USB 共享网络时，自动切换至 U 盘独立数据分区存放的 4B–8B 量化小模型（GGUF + `llama.cpp` 纯 CPU 推理），保证无网环境下仍可完成基础日志解析与引导修复。

### 2. 视觉信息补齐（OCR 桥接）

针对纯文本 DeepSeek 推理模型，内置本地轻量 OCR（Tesseract / PaddleOCR）将 QEMU 试开机截屏中的 Windows 蓝屏 Stop Code、故障驱动名（`*.sys`）与 UEFI 报错转为结构化 JSON 上下文喂给模型，降低对多模态大模型的依赖与 Token 成本：

```json
{
  "visual_context": {
    "source": "qemu_framebuffer_01.png",
    "stop_code": "0x0000007B",
    "failing_driver": "vmd.sys",
    "raw_ocr_text": "INACCESSIBLE_BOOT_DEVICE ... vmd.sys"
  }
}
```

### 3. 上下文工程原则（确定性探针先行）

Agent 启动后的首轮调用强制执行确定性体检脚本，3 秒内生成精简 JSON 体检报告（硬件摘要、分区表、EFI 目录、SMART 状态、最近 200 行报错日志）作为初始上下文，禁止 AI 上来盲目运行 Shell 命令。

## 二、系统修复专用工具集（MCP / Tool Wrapper）与风险分级

严禁向通用 Coding Harness 裸露无限制的 `root bash`。所有系统操作封装为受控 MCP 工具，实行三级风险权限管控：

| 风险等级 | 操作类型 | 执行条件 | 典型作用域 | 审计与保护 |
| --- | --- | --- | --- | --- |
| **Tier 0** | 全自动只读诊断 | 无需确认，Agent 自由调用 | 体检报告、只读读文件、注册表查询、内存快照试开机 | 自动记入诊断日志 |
| **Tier 1** | 沙盒快照内写入 | 自动放行，仅作用于 `/dev/shm` 快照 | 快照内改 `fstab`/注册表、重建 GRUB、禁用坏驱动 | 记录 CoW 变更栈 |
| **Tier 2** | 真机物理盘写入 | **强制拦截**：弹出 GUI 审批卡片 + 自动备份 | 写入真实硬盘、改引导/注册表/系统文件 | 人工点击放行 + 生成回滚脚本 |

### 核心工具 API 定义

```py
# Tier 0: 只读诊断
def collect_system_report() -> dict: ...
def read_target_file(path: str, max_lines: int = 500) -> str: ...
def inspect_win_registry(hive_path: str, key_path: str) -> dict: ...
def qemu_dry_run_boot(disk_image: str, os_type: str, timeout_sec: int = 30) -> dict: ...

# Tier 1: 沙盒快照内试修
def sandbox_apply_patch(patch_operations: list[dict]) -> dict: ...

# Tier 2: 物理盘写入（强制备份 + GUI 审批拦截）
def commit_fix_to_disk(change_set_id: str, backup_dir: str = "/mnt/usb_data/backups/") -> dict: ...
```

**特殊高危拦截器**：任何匹配 `mkfs.*`、`format`、`dd of=/dev/sd*`、删分区或改 MBR/GPT 表的命令，均强制升轨为红色高危预警并要求二次确认。

## 三、图形工作台（GUI）布局与交互设计

- **技术栈**：Python FastAPI 后端（`127.0.0.1:8000`）+ 轻量 Web 前端（Vue/React + Tailwind），以独立应用窗口（或 Tauri）嵌入 XFCE4 桌面开机自启。
- **左侧栏（状态与可视化区）**：顶部状态条（联网状态 / 当前模型 / SMART 健康度）、体检摘要卡片（识别出的 Linux/Windows 分区与加密状态）、以及基于 **noVNC** 的 QEMU 试开机实时监控窗（附带截屏、发送 `Ctrl+Alt+Del` 与查看串口日志按钮）。
- **右侧栏（AI 对话与审批区）**：展示 DeepSeek 流式推理与可折叠的工具调用轨迹；遇到 Tier 2 写入操作时暂停流式执行，弹出结构化**审批卡片**（列明变更摘要、完整命令、自动备份路径、潜在风险及【允许执行】【拒绝并重新分析】按钮）。
- **常用桌面软件协同**：任务栏常驻 Chromium（查资料、登录微软账号查 BitLocker 密钥、AI 网页 OAuth 登录）、文件管理器（一键拷贝救出重要数据）、GParted 与终端。

## 四、高效开发与热调试工作流

为彻底告别“改一行代码 → 重打 2 GB ISO → 刻录 U 盘 → 重启真机”的低效循环，开发期全程在宿主机 QEMU 虚拟化环境中热调试：

### 1. 故障靶盘库（`qcow2` Backing Files）

```bash
# 基于只读故障靶盘秒级创建临时测试盘，每次测完删掉重建即可复原现场
qemu-img create -f qcow2 \
  -b /var/lib/rescue_fixtures/fix_win11_deleted_efi.qcow2 \
  -F qcow2 /tmp/test_target.qcow2
```

### 2. QEMU + OVMF 共享目录热更新调试

```bash
qemu-system-x86_64 \
  -enable-kvm -m 4096 -smp 4 \
  -drive file=/usr/share/OVMF/OVMF_CODE.fd,if=pflash,format=raw,readonly=on \
  -drive file=/tmp/test_target.qcow2,format=qcow2 \
  -cdrom ./build/rescue_live_environment.iso \
  -fsdev local,security_model=none,id=fsdev0,path=./src \
  -device virtio-9p-pci,fsdev=fsdev0,mount_tag=host_src \
  -net user,hostfwd=tcp::2222-:22,hostfwd=tcp::8000-:8000 \
  -net nic
```

Live 系统内挂载 `host_src` 到 `/app/src` 后，在宿主机 IDE 改完代码即可实时热重载。

### 3. 代码仓库推荐目录结构

```txt
deepseek-rescue-harness/
├── iso-builder/        # Debian live-build 配置、hooks 与包清单
├── agent-core/         # 双模推理路由、Prompt 编排与 OCR 引擎
├── mcp-tools/          # Tier 0 / Tier 1 / Tier 2 受控工具集
├── qemu-sandbox/       # CoW 快照控制、QMP 截屏与 noVNC 桥接
├── web-ui/             # 双栏工作台与安全审批卡片前端
└── test-fixtures/      # 故障靶盘生成脚本与端到端回归测试
```

### 4. 真机交付

CI/脚本编出新 ISO 后，直接拖入已安装 Ventoy 的实体 U 盘覆盖即可开机真机验证，免去反复刻录。
