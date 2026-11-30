# AIPE 结构化演进规划（Roadmap）

[返回 README](../README.md) · [构建与发布](build-and-release.md) · [Linux MVP 复现](linux-mvp-reproduction.md) · [早期设计归档](archive/architecture.md)

> 本文档为当前 AIPE（AI 系统救援 U 盘）演进与商业化落地的唯一规划真源；早期立项阶段文档已归档至 `docs/archive/`。

---

## 一、产品定位与核心原则

AIPE 的目标是打造一款 **Agent-First（智能体原生驱动）** 的可商业化 AI 系统救援 PE。

### 核心设计决策

1. **Agent 作为第一性入口（取代传统菜单式向导）**
   - 不做死板的传统弹窗/向导界面，由内置的 **DeepSeek Harness（DSH）「维修模式」** 承担唯一交互中枢，通过对话与工具编排驱动硬件体检、故障定位、沙盒试修、数据抢救与系统安装。
   - 同时依托 DSH 客户端插件展示“Agent 正在做什么”，让整个排查与修复过程可见、可解释、可干预。
2. **只读优先与操作透明化铁律**
   - **批量只读先说明**：每一批只读操作执行前，Agent 必须先向用户简明说明“正在读取哪些对象、目的是验证什么问题”，并通过结构化卡片呈现摘要。
   - **非只读操作必报影响**：每一步非只读操作（沙盒试修、新建虚拟盘、按需装软、真机落盘）必须明确告知用户操作对象、预期改动、潜在风险与可逆/备份手段；真机写入在底层通过 DSH 审批流强制人工放行。
3. **纯云端推理路线**
   - 专注于在线大模型推理与网络兜底（含手机 USB 共享网络），不纳入离线本地小模型（4B–8B GGUF / `llama.cpp`）。
4. **暂缓项**
   - 开源协议合规梳理与商用授权审查暂不作为当前阻塞项，待核心产品能力与真机体验跑通后再集中收口。

---

## 二、当前基线状态与工程约束

对应仓库主干（`v0.1.2` 及后续桌面/启动动画更新）：

| 模块 | 当前已实现范围 | 对应位置 |
| --- | --- | --- |
| **Live 底座与启动** | Debian 13（Trixie）中文 GNOME Live；GPT + EFI 混合 UEFI ISO；熔金暮光 2K 壁纸与 `aipe-twilight` Plymouth 开机关机动画；CI 自动校验并发布 GitHub Release | [build-iso.sh](../iso-builder/build-iso.sh) · [build-iso.yml](../.github/workflows/build-iso.yml) |
| **桌面环境与维护工具** | `WhiteSur-Light-pink` / `WhiteSur-Dark-solid` / `Colloid` 桌面外观；Rime 拼音；udev + udisks2 全局只读保护（`ro,noload`）；GParted、Clonezilla、TestDisk、PhotoRec、ddrescue、`ntfs-3g` 等「PE 维护工具」；WorkBuddy 按需在线安装与 Dock 入口；AIPE Live 自动更新 | [desktop.list.chroot](../iso-builder/gnome/desktop.list.chroot) · [aipe-workbuddy](../iso-builder/gnome/aipe-workbuddy) · [aipe-update](../iso-builder/gnome/aipe-update) |
| **DSH「维修模式」与沙盒试修** | 从上游固定提交 `841f76d` 构建 DeepSeek Harness Linux 桌面端；注入 `@aipe/dsh-repair` 与 `@aipe/dsh-repair-tool`；支持 Debian 13 UEFI 单盘独立 `.qcow2` 的 `fstab`、`grub`、`initramfs` 只读取证与增量盘二次启动验证 | [cordis.patch.yml](../iso-builder/deepseek-harness/repair-bundle/cordis.patch.yml) · [verify-repair.mjs](../iso-builder/deepseek-harness/repair-tool/verify-repair.mjs) · [linux_mvp.py](../qemu-sandbox/linux_mvp.py) |
| **无人值守装机** | Agent 编排 Debian 13 netinst（preseed + 串口信号）与 Windows 11 x64（UEFI + Secure Boot + `swtpm` + `Autounattend.xml` + OCR 画面识别）写入全新 QEMU 虚拟盘 | [aipe-install](../iso-builder/gnome/aipe-install) · [install-tools.mjs](../iso-builder/deepseek-harness/repair-tool/install-tools.mjs) |

### 必须正视的现实约束

1. **ISO 体积已逼近 2 GiB 天花板**：`v0.1.2` 已达 `1.91 GiB`（距离 CI 与 GitHub Releases 的 `2 GiB` 上限仅余几十 MB），必须先瘦身或解耦分发通道，否则后续无法继续塞入全量固件与工具。
2. **GNOME + Electron 内存基线较高**：Live 底座加上 GNOME Shell、DeepSeek Harness（Electron）和系统盘运行态本身占用较可观的内存，在 8 GB 机器上不能再把大型 CoW 增量层和 Windows 试开机全硬塞进内存盘 `/dev/shm`。
3. **硬件损伤与加密边界**：存在物理坏道的硬盘经不起普通全盘扫描或试开机读取；开启 OEM BitLocker 硬件 TPM 绑定或处于休眠脏卷状态的 Windows 系统不能假设在 QEMU 里一定能无条件试开机。

---

## 三、DSH「维修模式」优化与插件可视化架构

基于上游 `deepseek-harness`（`841f76d`）已核实的插件与扩展槽机制，不魔改 DSH 核心，通过 **Host 侧插件 + Client 侧插件** 实现“Agent First + 全程透明可见”。

### 1. 两段式硬件熔断与透明交互流程

- **Stage 0（零挂载物理健康速筛，防坏道盘读死）**：新会话首轮或接入磁盘分析时，先告知用户正在做无侵入健康检查，仅运行不挂载文件系统的 `smartctl` / `nvme smart-log` 与内核 `dmesg` I/O 报错探测。**一旦发现物理坏道、介质错误或 SMART 预故障立即熔断**：禁止后续分区挂载、文件系统遍历和 QEMU 试开机，直接引导进入 `data-salvage`（`ddrescue` 抢救）。
- **Stage 1（系统画像，代替传统开屏向导）**：确认物理盘健康后，Agent 批量只读采集分区表、EFI、OS 指纹与网络状态，再用自然语言总结现状并给出 2~3 个可执行方向。
- **写操作三分级门禁与事务保护**：

| 级别 | 操作范围 | 告知要求 | 门禁与系统保护机制 |
| --- | --- | --- | --- |
| **Tier 0 · 只读取证** | 物理健康速筛、磁盘拓扑、只读挂载读文件与日志 | 批量说明“查什么、为什么查” | 自动放行，结果以卡片摘要展示 |
| **Tier 1 · 沙盒 / 隔离写入** | 创建 CoW overlay 增量盘试修、新建 QEMU 盘装机、按需在线安装辅助软件 | 说明占用空间/耗时，明确声明“不改动原物理盘” | 用户指定或确认目标后执行；启动 QEMU 前校验可用内存与 KVM |
| **Tier 2 · 真机物理盘写入** | 改写物理盘 `fstab`、GRUB/EFI、Windows BCD/注册表、驱动或分区 | 逐项展示修改文件、`diff` 预览、最坏情况影响与自动备份路径 | **`tools/pre-execute` 拦截返回 `ask`**，由 DSH 原生审批卡片强制人工确认；底层落盘器执行事务锁（确认未挂载 → 临时 `blockdev --setrw` → 备份写入校验 → **`finally` 强制恢复 `blockdev --setro`**） |

### 2. 嵌入式 Skill 体系

利用上游 `@deepseek-ai/dsh-skill`（`ctx.skills.register` / `registerProvider`）、`@deepseek-ai/dsh-tool-skill` 与 `@deepseek-ai/dsh-client-ui-skill` 将救援能力封装为插件内嵌 Skill，支持**模型按需加载**和**用户输入 `/` 快捷调用**：

| Skill 标识 | 适用场景 | 核心能力与安全约束 |
| --- | --- | --- |
| `hardware-triage` | 每次救援起点 | 先行零挂载 Stage 0 健康熔断，通过后再采集分区表、EFI、OS 指纹、加密状态与联网状态 |
| `linux-boot-repair` | Linux 无法启动 | 适配真实物理盘及 LVM / Btrfs / XFS / 独立 `/boot`，执行 CoW 试开机 → `diff` → 审批落盘 |
| `windows-boot-rescue` | Windows 蓝屏/引导损坏 | 离线解析 BCD/EFI/`SYSTEM` 注册表（`hivex`）与休眠脏卷标记；在满足内存/KVM/解密条件时，用 QEMU + `swtpm` + 防假蓝屏快照试开机并配合 OCR 提取蓝屏码；不满足试开机条件时自动退回离线静态诊断与修复方案 |
| `data-salvage` | SMART 告警/坏道/误删 | 检测到硬件告警时**锁定禁止原盘写修与试开机**，规划只读拷贝、`ddrescue` 镜像抢救或 `TestDisk`/`PhotoRec` 恢复 |
| `encrypted-volume` | BitLocker / LUKS 加密盘 | 引导用户提供本地密钥/恢复密钥文件（不进模型上下文），调用 `dislocker` / `cryptsetup` 只读挂载 |
| `network-rescue` | Live 联网故障 | 识别缺失无线固件、DNS/代理异常，无 Wi-Fi 驱动时引导手机 USB 共享网络并激活连接 |
| `unattended-deploy` | 系统重装/虚拟机部署 | 复用 `aipe-install`，扩展装机前容量检查、ISO 校验与多镜像安装编排 |

### 3. DSH 客户端可视化插件（展示“Agent 在做什么”）

在 `@aipe/dsh-repair-tool`（或独立客户端包 `@aipe/dsh-repair-ui`）的 `package.json` 声明 `"dsh": { "client": { "platform": "web" } }`，挂载上游原生扩展槽：

1. **工具调用专属卡片（`tool.call.toolview`）**：覆写体检、试修、画面识别等工具的三阶段（`preparing` / `start` / `result`）视图，展开后展示摘要表格、配置 `diff` 与借助 `loadImage` 渲染的 QEMU 截屏。
2. **原生高危写盘审批门禁（`tools/pre-execute` + `ui-approval`）**：Host 侧拦截 Tier 2 写入返回 `ask` 并传入分段 `warning` 风险说明，由 `@deepseek-ai/dsh-client-ui-approval` 在输入区弹出原生确认卡片。
3. **右侧边栏实时工作台（`ctx.sidebarRightTabs.register` + `sidebar.right.pane.tab`）**：提供 `aipe-live-status` 面板（可停靠/浮窗/全屏），实时呈现磁盘只读锁状态（`RO=1`）、阶段时间线、串口/OCR 摘要及 `ddrescue` 抢救进度。
4. **全局只读安全指示（`shell.overlay`）**：在角落提供极简状态徽标（标示当前物理盘只读锁状态或后台沙盒运行状态）。

---

## 四、驱动与硬件通用化方案

确保救援 U 盘在各类品牌台式机与笔记本上达到“能启动、能认盘、能联网、不黑屏”：

| 领域 | 通用化策略 | 关键配置 / 工具 |
| --- | --- | --- |
| **存储控制器** | `initramfs` 打入全量常见存储与阵列驱动，解决新本认不出系统盘问题 | `nvme`、`vmd`（Intel VMD/RST）、`ahci`、`sd_mod`、`uas`、`usb_storage`、`dm_mod`、`lvm2`、`mdadm` |
| **QEMU 沙盒硬件对齐与资源准入** | 按真机盘类型动态匹配虚拟控制器，且启动前强校验宿主可用 RAM、`KVM` 与加密/休眠状态 | NVMe 走 `-device nvme`、SATA 走 `ich9-ahci`；CoW 增量盘优先放外置可写区而非硬塞 `/dev/shm`；无 KVM/低内存/无密钥 BitLocker 时自动降级纯静态分析 |
| **网络与无驱兜底** | 在体积可控前提下补齐主流网卡固件，并内置手机 USB 共享网络作为兜底 | `firmware-linux`、`firmware-iwlwifi`、`firmware-realtek`、`firmware-atheros`、`firmware-mediatek`、`firmware-brcm80211`、`usbmuxd`、`libimobiledevice-utils`、内核 `ipheth`/`rndis_host`/`cdc_ether` |
| **显卡与显示降级** | 防止独显黑屏花屏导致无法进入桌面 | GRUB 提供「标准图形模式」与「安全图形模式（`nomodeset`）」；保留控制台 `dsh` CLI 兜底 |
| **Secure Boot 与启动兼容** | 尽量免去用户进 BIOS 关闭安全启动的步骤 | 复用 Debian 官方签名内核 + `shim-signed` + `grub-efi-amd64-signed`（同时评估 Legacy BIOS 兼容入口） |

---

## 五、分阶段实施路线图与当前进展

> 注：Phase 1–3 的核心仓库实现与 QEMU/KVM/OVMF 端到端回归均已在 `v0.1.5` 中完成（`< 2 GiB` 红线控制为 `~1.974 GiB`）；仅“离线外部分发 CDN / 商业账号计费后端 / 开源许可收口”属于 Phase 4 外部基础设施或明确暂缓项。

### Phase 1：ISO 瘦身解耦、硬件通用底座与 DSH 行为规范（已完成底座与控制 `< 2 GiB`）
- **目标**：先解决体积瓶颈与真机启动兼容性，并确立 Agent-First 交互规范。
- **关键任务**：
  1. [x] **ISO 体积控制**：在纳入完整驱动、Plymouth 动画与救援组件后仍将 `aipe-live-amd64.iso` 稳定控制在 `< 2 GiB`（`v0.1.5` 实测 `2,119,448,576` 字节，约 `1.974 GiB`）；独立 CDN 溢出分区留待 Phase 4；
  2. [x] **驱动与启动兼容**：已打入 `nvme`/`vmd`/`dm_mod`/`md_mod`/`ipheth`/`rndis_host`/`cdc_ether` 等 `initramfs-modules`、手机 USB 共享网络套件（`usbmuxd`/`libimobiledevice-utils`）、GRUB `nomodeset` 安全图形入口（含 `gnome-session-xsession` + `fbdev`/`vesa`/`libinput`）与 Console Rescue 兜底入口（Secure Boot `shim-signed` 评估留待真机签名发布阶段）；
  3. [x] **DSH 规范与嵌入式 Skill 底座**：已更新 [cordis.patch.yml](../iso-builder/deepseek-harness/repair-bundle/cordis.patch.yml) 与 [iso-builder/gnome/AGENTS.md](../iso-builder/gnome/AGENTS.md)，启用 `tool-skill` 与 7 个内置救援 Skill；
  4. [x] 清理不再使用的空占位目录（`agent-core/`、`mcp-tools/`、`web-ui/`）。
- **验收**：已在 QEMU/OVMF 下实机验证体积 `< 2 GiB`、GRUB 安全图形模式（`nomodeset`）进入桌面、`initramfs` 驱动模块收录，以及 NAT/USB 网卡工具链路就绪。

### Phase 2：DSH 可视化插件与真机物理盘事务级审批闭环（已完成实现与实机验证）
- **目标**：在 DSH 内可视化 Agent 动作，打通真实物理盘只读快照试修与事务级落盘。
- **关键任务**：
  1. [x] 为 `@aipe/dsh-repair-tool` 增设 `./client` 前端入口（[client.js](../iso-builder/deepseek-harness/repair-tool/client.js)），注册 `tool.call.toolview`、`sidebar.right.pane.tab` 实时状态面板与 `shell.overlay`；
  2. [x] 实现 Host 侧 `tools/pre-execute` 门禁 + 审批触发、结构化报告导出（`export-report`），以及具备 `try ... finally` 强制恢复 `blockdev --setro` 的物理盘事务落盘器（[aipe_rescue.py](../qemu-sandbox/aipe_rescue.py) 自动备份 + `rollback.sh`）；
  3. [x] 升级 [linux_mvp.py](../qemu-sandbox/linux_mvp.py) 与 [aipe_rescue.py](../qemu-sandbox/aipe_rescue.py)：支持多分区（`/boot`、`/boot/efi`、ext4/btrfs/xfs）、Stage 0 零挂载健康熔断、非 root `sysfs`/`sudo -n` 适配、`salvage-plan` 与 `unlock-volume`（LUKS/BitLocker 密钥路径只读解锁）。
- **验收**：已在 QEMU 实机验证 NVMe/SATA/USB 全盘 `RO=1` 且零自动挂载、Stage 0 熔断拦截、NTFS 只读挂载及写/rw 拒止、非 root `salvage-plan`、事务提交与 `rollback.sh` 回滚，以及 Live 内嵌套 KVM 修复 Debian 13 `fstab` 与 `grub` 故障。

### Phase 3：Windows 启动救援与自动化回归矩阵（已完成核心引擎与本地/Live 验收）
- **目标**：补齐装机量最大的 Windows 故障救援能力，建立 ISO 级回归验证。
- **关键任务**：
  1. [x] 落地 [aipe_windows.py](../qemu-sandbox/aipe_windows.py) 与 `aipe-rescue` 引擎：Windows EFI/BCD/休眠/BitLocker 检查（`inspect-windows`）、`hivex` 离线注册表修补、`swtpm` TPM2 + 防假蓝屏 QEMU 沙盒与 `tesseract` OCR 蓝屏码提取，以及无 KVM/低内存自动静态降级；
  2. [x] 建立单元单测（[test_aipe_rescue.py](../tests/test_aipe_rescue.py) 覆盖 Windows 注册表/OCR/BitLocker 门禁与回滚，[test_dsh_plugin.mjs](../tests/test_dsh_plugin.mjs)）与多角度 QEMU/OVMF 端到端套件（[qemu_e2e_suite.py](../tests/qemu_e2e_suite.py) + [guest_verify.sh](../tests/guest_verify.sh)，覆盖合成 Windows-EFI 磁盘、`swtpm`、`tesseract` OCR 及 Debian 13 真实嵌套 KVM 修复）；
  3. [x] 在 CI（[build-iso.yml](../.github/workflows/build-iso.yml)）启用构建产物校验与摘要留档（完整桌面端 QEMU 端到端回归作为发版前门禁由 `tests/qemu_e2e_suite.py` 执行）。

### Phase 4：商业化账号、持久化与远程协同（后续外部基建收口）
- **目标**：去除极客使用门槛，具备独立产品交付与运营能力。
- **关键任务**：
  1. 接入统一账号登录与云端推理网关/额度计费，取代用户手动填 DeepSeek API Key；
  2. 实现 U 盘独立持久化数据分区（加密保存凭据、Wi-Fi 配置、维修工单报告与按需安装应用，并可作为 CoW overlay 溢出空间）；
  3. 切换 [aipe-update](../iso-builder/gnome/aipe-update) 至独立 CDN/对象存储支持差分升级，并补充专家远程接管协同能力；
  4. 交付前统一完成开源/商用授权合规梳理（当前明确暂缓）。
