/** Embedded AIPE rescue skills registered into DSH host skill registry. */

const SKILLS = [
  {
    name: 'hardware-triage',
    description: '两段式硬件体检：先零挂载 SMART/IO 熔断，再采集分区、EFI、OS 指纹、加密与联网状态。',
    content: `# hardware-triage
1. 调用前向用户说明：即将进行只读无挂载硬件健康与系统布局体检。
2. 调用 \`hardware_triage\`。
3. 若 \`stage0.circuitBreaker === "TRIPPED"\`，立即向用户告警并阻止任何挂载、修复或 QEMU 试开机，转入 \`data-salvage\`。
4. 若健康，结合 \`stage1\`、\`admission\`（RAM/KVM）和 \`network\` 用自然语言向用户总结当前机器状态，并给出最合适的 2~3 个下一步选项。`,
  },
  {
    name: 'linux-boot-repair',
    description: 'Linux 启动故障诊断与 CoW 增量盘试修（fstab、GRUB、initramfs，支持单盘与多分区）。',
    content: `# linux-boot-repair
1. 告知用户即将只读采集目标镜像/磁盘的启动日志、fstab、GRUB 与分区标识；先结合 \`hardware_triage\` 确认 \`admission.fixturesMounted\` 与可用块设备，仅在 \`fixturesMounted === true\` 时可使用样本名 \`fstab\`/\`grub\`/\`initramfs\`，否则传入用户指定的真实镜像或块设备绝对路径，再调用 \`inspect_linux_boot_failure\`。
2. 依据真实串口报错与配置决定策略（禁止按文件名猜测）。
3. 告知用户将在独立增量盘试修（不修改原盘），调用 \`verify_linux_boot_repair\` 验证二次启动及基础盘 SHA-256。
4. 若需落盘真实物理磁盘，必须先告知改动 diff、影响与备份路径，再调用 \`commit_physical_repair\` 触发审批弹窗。`,
  },
  {
    name: 'windows-boot-rescue',
    description: 'Windows EFI/BCD/蓝屏诊断与防假蓝屏 CoW 沙盒试开机（支持 VMD 临时修补与 OCR）。',
    content: `# windows-boot-rescue
1. 先向用户说明检查目的，调用 \`inspect_windows_boot\` 检查 EFI/BIOS 引导、BCD、hiberfil.sys 脏卷、BitLocker、驱动 Start 状态及主机 KVM/RAM 准入条件。
2. 若 \`sandboxEligible\` 为 true，结合 \`admission.workspaceStorage\` 与 \`writableDestinations\` 确认临时沙盒空间充足后，调用 \`verify_windows_boot_sandbox\`（可传 \`outputDir\`）在独立增量盘模拟真机控制器（NVMe/AHCI）试开机并轮询截屏 OCR。
3. 若不满足试开机条件（低内存、无 KVM 或 BitLocker 锁死），明确说明原因并降级为静态只读分析或引导 \`encrypted-volume\`。
4. 真实落盘时通过 \`commit_physical_repair\` 提交持久项（支持分区内路径及二进制载荷，自动过滤仅用于沙盒的 \`temporaryOverlayOnly\` 驱动项）。`,
  },
  {
    name: 'data-salvage',
    description: '针对 SMART 告警盘、坏道盘或误删数据的安全只读抢救与 ddrescue 镜像规划。',
    content: `# data-salvage
1. 发现坏道、SMART 告警或用户以抢救数据为首要目标时，严禁对源盘执行写修复或频繁扫描。
2. 先参考 \`hardware_triage\` 返回的 \`admission.workspaceStorage\` 与 \`admission.writableDestinations\`；Live 根分区为内存 \`tmpfs\` 叠加层，切勿将大镜像写回 \`$HOME\` 或 \`/tmp\`，必须选择外接可写数据盘挂载点作为 \`destinationDir\`，再调用 \`plan_data_salvage\` 校验剩余空间。
3. 说明拷贝规模与耗时后，引导用户在只读源盘前提下执行安全镜像抢救或推荐 PE 维护工具中的 ddrescue / TestDisk / PhotoRec。`,
  },
  {
    name: 'encrypted-volume',
    description: 'BitLocker 与 LUKS 加密卷的只读解锁挂载（仅通过本地密钥文件路径，不回显秘密）。',
    content: `# encrypted-volume
1. 引导用户将恢复密钥、口令或 \`.bek\` 启动密钥放到本地受限权限文件（chmod 600），绝不要在对话中贴出或索取明文密码。
2. 说明只读挂载范围后调用 \`unlock_encrypted_volume\`，传入密钥文件路径与目标只读挂载点（工具按文件系统自动适配安全只读挂载参数，且不将口令暴露在命令行参数中）。`,
  },
  {
    name: 'network-rescue',
    description: 'Live 救援环境联网排查、无线固件缺失定位与手机 USB 共享网络引导。',
    content: `# network-rescue
1. 调用 \`hardware_triage\` 读取 \`network\` 状态（网卡列表、IPv4 与 USB 共享识别）。
2. 若无有效上行网络或缺少无线固件，引导用户用数据线连接 Android/iPhone 并开启 USB 网络共享，Live 已内置 usbmuxd 与驱动可即插即用。`,
  },
  {
    name: 'unattended-deploy',
    description: 'Debian 13 与 Windows 11 无人值守安装到全新 QEMU 虚拟磁盘。',
    content: `# unattended-deploy
1. 先用 \`inspect_installation_iso\` 检查本地 ISO 布局；Windows 如缺版本索引可用 \`list_windows_install_editions\`。
2. 密码与产品密钥仅传递用户指定的本地文件绝对路径。
3. 先核对 \`hardware_triage\` 的 \`admission.workspaceStorage\` 与 \`admission.writableDestinations\`：Live \`$HOME\` 位于内存 \`tmpfs\`（通常仅 ~2 GiB 可用），创建虚拟磁盘与安装输出 \`output\` 须放在容量充足的外部可写挂载盘（否则建议仅小容量测试或先挂载外接数据盘）；说明占用后调用 \`start_vm_installation\`，并用 \`observe_vm_installation\` 跟进真实来宾完成信号。`,
  },
]

export function registerAipeSkills(ctx) {
  const skills = ctx.get?.('skills') ?? ctx.skills
  if (!skills || typeof skills.register !== 'function') return []
  const disposers = []
  for (const item of SKILLS) {
    disposers.push(skills.register({
      name: item.name,
      description: item.description,
      source: 'bundled',
      invocation: {
        modelInvocable: true,
        userInvocable: true,
      },
      content: item.content,
    }))
  }
  return disposers
}
