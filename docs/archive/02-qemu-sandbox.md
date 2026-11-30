# 02\_QEMU沙盒试开机与Windows防假蓝屏引擎

[Notion 原文](https://app.notion.com/p/426a1570caad81d798a7e0e2d2d6c4fe)

返回主文档：[AI 自动修复系统 U 盘 — 总览与主架构设计（Master）](architecture.md)

## 一、设计目标与安全红线

### 1. 核心目标

在 Live 救援系统内部利用 **QEMU + KVM + OVMF** 对受损物理硬盘构建无侵入式的“零写入试开机沙盒”：

- 避免在真实硬件上反复重启受损系统，降低二次破坏风险。
- 完整捕获系统运行时引导报错（Linux 串口内核日志、Windows BSOD 蓝屏画面与 Stop Code）。
- 建立 **“静态分析 → 沙盒试修 → 虚拟验机 → 审批后落盘真机”** 的闭环作业流。

### 2. 不可违背的安全红线

- **严禁并发挂载**：启动 QEMU 前，必须校验并彻底卸载（`umount`）目标物理块设备及其所有子分区，杜绝宿主机与虚拟机同时操作同一文件系统导致元数据撕裂。
- **物理盘全程只读**：严禁把物理块设备直接以可写方式挂入 QEMU。一律在内存盘（`/dev/shm`）创建基于物理盘的 `qcow2` 写时复制（Copy-on-Write）增量快照层。

## 二、启动前探测与自动参数匹配

```txt
[物理硬盘 /dev/nvme0n1]
   ├─► 1. 分区表与引导模式检测 (parted / blkid)
   │      ├─ GPT ──► q35 + OVMF (UEFI)
   │      └─ MBR ──► i440fx + SeaBIOS (Legacy)
   ├─► 2. 操作系统类型识别 (只读挂载探测)
   │      ├─ Linux   ──► /etc/os-release & GRUB/systemd-boot
   │      └─ Windows ──► System32/config/SYSTEM & EFI/Microsoft/Boot/bootmgfw.efi
   ├─► 3. 硬件虚拟化能力检查 (/dev/kvm)
   │      ├─ KVM 可用   ──► 开启 -enable-kvm
   │      └─ KVM 不可用 ──► Linux 降级 TCG；Windows 自动跳过试开机，回退纯静态分析
   └─► 4. 全盘加密检测 (LUKS / BitLocker)
          ├─ LUKS      ──► 解锁后再挂载
          └─ BitLocker ──► 输入 48 位恢复密钥 ──► dislocker 解密后接入 Overlay
```

## 三、Windows 真机盘防假阳性蓝屏配置规范

| 假蓝屏诱因 | 崩溃代码 / 现象 | 根因分析 | QEMU 启动参数 / 快照预修补方案（仅作用于 Overlay） |
| --- | --- | --- | --- |
| **1. 磁盘控制器驱动缺失** | `INACCESSIBLE_BOOT_DEVICE` (0x7B) | 真机 Windows 未预装 VirtIO 驱动 | 禁用 `virtio-blk`/`virtio-scsi`；原机 NVMe 盘配 `-device nvme`，SATA 盘走 `q35` 内置 `ich9-ahci`，复用 Windows 内置 `stornvme.sys` / `storahci.sys` |
| **2. Intel VMD / RAID 注册表禁用** | `INACCESSIBLE_BOOT_DEVICE` (0x7B) | 11 代+ Intel 笔记本开启 VMD 时，`stornvme` 的 `Start` 值常为 `3`（手动）而非 `0`（开机加载） | 用 `qemu-nbd` 挂载内存快照，调用 `hivexsh` / `chntpw` 临时把快照层 `stornvme` 与 `storahci` 的 `Start` 改为 `0`（不动真机盘） |
| **3. NVRAM 丢失与回退路径缺失** | 卡在 UEFI Shell 或 `0xc000000e` | 全新 OVMF NVRAM 无真机启动项，且 ESP 缺少默认回退文件 | 每次拷贝独立可写 `OVMF_VARS.fd` 到 `/dev/shm`；若快照 ESP 缺少 `\EFI\BOOT\BOOTX64.EFI`，将 `\EFI\Microsoft\Boot\bootmgfw.efi` 复制过去 |
| **4. Secure Boot / TPM 2.0 校验** | `0xc0000242` 或卡在恢复界面 | Windows 11 依赖安全启动与 TPM 2.0 | 选用带微软证书的 `OVMF_CODE_4M.secboot.fd`  • `OVMF_VARS_4M.ms.fd`；后台拉起 `swtpm` 提供临时虚拟 TPM 2.0（BitLocker 仍需恢复密钥解锁） |
| **5. 显示驱动崩溃** | 黑屏 / `VIDEO_TDR_FAILURE` | 虚拟环境无法初始化真机独显驱动 | 统一使用 `-device VGA,vgamem_mb=64`，强制回退至微软基本显示适配器，保障 QMP `screendump` 与 noVNC 稳定输出 |
| **6. 时钟同步与网络超时** | `CLOCK_WATCHDOG_TIMEOUT` | 缺少 Hyper-V 时钟特性或后台网络超时 | `-cpu host,hv_relaxed,hv_spinlocks=0x1fff,hv_vapic,hv_time`，并加 `-net none` 隔离网络 |

## 四、参考执行流水线与标准命令模板

```bash
#!/usr/bin/env bash
set -euo pipefail

PHYSICAL_DISK="/dev/nvme0n1"
OVERLAY_DIR="/dev/shm/sandbox_vm"
OVERLAY_IMG="${OVERLAY_DIR}/win_overlay.qcow2"
VARS_TEMPLATE="/usr/share/OVMF/OVMF_VARS_4M.ms.fd"
GUEST_VARS="${OVERLAY_DIR}/OVMF_VARS.fd"
QMP_SOCK="${OVERLAY_DIR}/qmp.sock"
SERIAL_LOG="${OVERLAY_DIR}/serial.log"

mkdir -p "${OVERLAY_DIR}"

# 1. 物理盘安全校验与卸载（红线保障）
for part in $(lsblk -ln -o MOUNTPOINT "${PHYSICAL_DISK}" | grep -v '^$'); do
    umount -l "${part}" || { echo "ERROR: Failed to unmount ${part}"; exit 1; }
done

# 2. 在 /dev/shm 创建 Copy-on-Write 内存增量快照
qemu-img create -f qcow2 -F raw -b "${PHYSICAL_DISK}" "${OVERLAY_IMG}"
cp "${VARS_TEMPLATE}" "${GUEST_VARS}"

# 3. 可选：通过 qemu-nbd 在快照层预修补 stornvme/storahci Start=0 与 BOOTX64.EFI
# modprobe nbd max_part=16 && qemu-nbd --connect=/dev/nbd0 "${OVERLAY_IMG}"
# ... hivexsh/chntpw 修改注册表后断开 ...
# qemu-nbd --disconnect /dev/nbd0 && udevadm settle

# 4. 启动 QEMU 试开机沙盒
qemu-system-x86_64 \
    -name "Sandbox-Validation-VM" \
    -machine q35,accel=kvm,smm=on \
    -cpu host,hv_relaxed,hv_spinlocks=0x1fff,hv_vapic,hv_time \
    -m 4096 \
    -smp 4 \
    -drive file=/usr/share/OVMF/OVMF_CODE_4M.secboot.fd,if=pflash,format=raw,readonly=on \
    -drive file="${GUEST_VARS}",if=pflash,format=raw \
    -drive file="${OVERLAY_IMG}",if=none,id=drive-boot,format=qcow2,cache=unsafe \
    -device nvme,drive=drive-boot,serial=sys_boot_nvme \
    -device VGA,vgamem_mb=64 \
    -net none \
    -serial file:"${SERIAL_LOG}" \
    -qmp unix:"${QMP_SOCK}",server,nowait \
    -vnc 127.0.0.1:0 \
    -daemonize
```

## 五、运行时遥测采集与“对照组”二分诊断法

- **Linux 遥测**：实时读取 `/dev/shm/sandbox_vm/serial.log`，匹配 `Kernel panic`、`Call Trace`、`fstab` 挂载失败及卡死的 `systemd` 服务；必要时通过 QMP 发送按键进入单用户模式。
- **Windows 遥测**：每隔 2 秒通过 QMP 下发 `screendump` 抓取画面，输入本地轻量 OCR（Tesseract / PaddleOCR）提取蓝屏 Stop Code（如 `CRITICAL_PROCESS_DIED`、`INACCESSIBLE_BOOT_DEVICE`）、故障驱动名（`*.sys`）及 WinRE 界面状态。
- **硬件故障“对照组”判据**：若物理真机开机黑屏/蓝屏，但在 QEMU 标准 VGA + 通用磁盘环境下顺利进入登录界面，Agent 可直接排除引导与核心系统文件损坏，将排查范围收窄至**真机独显驱动、外设冲突或主板 BIOS/ACPI 固件问题**。

## 六、沙盒试修 → 验机 → 落盘真机状态机

```txt
[1. 只读静态采集] ──► [2. QEMU 初次试开机复现] ──► [3. 内存快照内应用修复补丁]
                                                           │
                                                           ▼
[7. 自动备份并落盘真机] ◄── [6. GUI 审批卡片授权] ◄── [4. 二次试开机验机]
                                                           │ (验证失败)
                                                           └──► 放弃当前快照，回退 Step 3 调整方案
```
