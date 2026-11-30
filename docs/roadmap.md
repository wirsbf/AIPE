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

## 五、分阶段实施路线图

### Phase 1：ISO 瘦身解耦、硬件通用底座与 DSH 行为规范
- **目标**：先解决当前 1.91 GiB 的体积瓶颈与真机启动兼容性，并确立 Agent-First 交互规范。
- **关键任务**：
  1. **ISO 体积瘦身与存储解耦**：评估用 `qemu-nbd` + 原生文件系统工具替代重型 `guestfish`（`libguestfs`）、评估是否精简独立 `chromium` 与完整 `fonts-noto-cjk` 子集，为固件和工具包腾出空间；并设计支持独立 CDN/对象存储或 U 盘扩展分区的方案，摆脱 GitHub Releases 2 GiB 单文件上限；
  2. **驱动与启动兼容**：补全 `vmd` / RAID / LVM / 手机 USB 共享网络驱动及可控体积的固件包，增加 GRUB `nomodeset` 安全图形入口与 `shim-signed` Secure Boot；
  3. **DSH 规范与嵌入式 Skill 底座**：重构 [cordis.patch.yml](../iso-builder/deepseek-harness/repair-bundle/cordis.patch.yml) 与 [iso-builder/gnome/AGENTS.md](../iso-builder/gnome/AGENTS.md)，在 [repair-tool](../iso-builder/deepseek-harness/repair-tool/package.json) 接入 `@deepseek-ai/dsh-skill`（先落地两段式 `hardware-triage` 熔断与 `network-rescue`）；
  4. 清理或归档不再使用的空占位目录（`agent-core/`、`mcp-tools/`、`web-ui/`）。
- **验收指标**：在加入新驱动与功能后 ISO 体积仍留有充足安全余量（或已切换独立分发）；在开启 Secure Boot、Intel VMD 及手机 USB 共享网络环境下正常进桌面、认盘并联网。

### Phase 2：DSH 可视化插件与真机物理盘事务级审批闭环
- **目标**：在 DSH 内可视化 Agent 动作，打通真实物理盘只读快照试修与事务级落盘。
- **关键任务**：
  1. 为 `@aipe/dsh-repair-tool` 增设 `./client` 前端入口，注册 `tool.call.toolview`、`sidebar.right.pane.tab` 实时状态面板与 `shell.overlay`；
  2. 实现 Host 侧 `tools/pre-execute` 门禁 + `@deepseek-ai/dsh-client-ui-approval` 审批卡片，以及具备 `try ... finally` 强制恢复 `blockdev --setro` 的物理盘事务落盘器（自动备份 + 回滚脚本）；
  3. 将 [linux_mvp.py](../qemu-sandbox/linux_mvp.py) 升级为通用磁盘沙盒引擎：支持物理块设备 + 外置可写区 CoW overlay、内存/KVM 准入预检、LVM/Btrfs/XFS/独立 `/boot` 布局，并落地 `data-salvage` 与 `encrypted-volume` Skill。
- **验收指标**：Bad/SMART 告警盘 100% 触发 Stage 0 熔断不进入挂载/QEMU；所有 Tier 2 写盘调用必须经过审批卡片放行，写入结束或异常中断后设备均恢复 `RO=1`。

### Phase 3：Windows 启动救援与自动化回归矩阵
- **目标**：补齐装机量最大的 Windows 故障救援能力，建立 ISO 级回归验证。
- **关键任务**：
  1. 落地 `windows-boot-rescue` Skill 与沙盒引擎：BCD/EFI 修复、`hivex` 离线注册表修补、休眠脏卷/BitLocker 检测与回退、QEMU + `swtpm` + 防假蓝屏快照试开机、QMP 截屏 + OCR 蓝屏码提取；
  2. 构建 Windows 典型启动故障靶盘库（EFI 损坏、BCD 丢失、`0x7B` 控制器异常、坏驱动蓝屏）与自动化测试脚本；
  3. 在 CI 中增加构建后 QEMU 自动冒烟验收（验证 Plymouth 动画、GNOME 启动、DSH 插件加载、只读保护及核心工具可用性）。
- **验收指标**：Linux 与 Windows 典型引导故障均可在满足条件时通过沙盒验机并可审计落盘，条件受限（无 KVM/低内存/无密钥 BitLocker）时可安全降级为静态分析。

### Phase 4：商业化账号、持久化与远程协同（后续收口）
- **目标**：去除极客使用门槛，具备独立产品交付与运营能力。
- **关键任务**：
  1. 接入统一账号登录与云端推理网关/额度计费，取代用户手动填 DeepSeek API Key；
  2. 实现 U 盘独立持久化数据分区（加密保存凭据、Wi-Fi 配置、维修工单报告与按需安装应用，并可作为 CoW overlay 溢出空间）；
  3. 切换 [aipe-update](../iso-builder/gnome/aipe-update) 至独立 CDN/对象存储支持差分升级，并补充一键导出维修报告与专家远程接管协同能力；
  4. 交付前统一完成开源/商用授权合规梳理。
