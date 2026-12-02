import { execFile } from 'node:child_process'
import { mkdir, readdir, readFile, statfs } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { defineTool } from '@deepseek-ai/dsh-tools'

const run = promisify(execFile)
const rescueBin = process.env.AIPE_RESCUE_BIN || '/usr/local/bin/aipe-rescue'
const stateRoot = join(process.env.XDG_STATE_HOME || join(homedir(), '.local', 'state'), 'aipe')

async function callRescue(args, signal, timeout = 120_000) {
  try {
    const { stdout } = await run(rescueBin, args, {
      signal,
      timeout,
      maxBuffer: 1_000_000,
      env: { PATH: '/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', LANG: 'C.UTF-8' },
    })
    return JSON.parse(stdout)
  } catch (error) {
    signal?.throwIfAborted()
    throw new Error(error.stderr?.trim() || error.message)
  }
}

function jsonTextOutput(properties) {
  return {
    schema: { type: 'object', additionalProperties: false, properties },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  }
}

const hardwareTriage = defineTool({
  name: 'hardware_triage',
  description: '执行两段式只读体检：先零挂载 SMART/IO 健康熔断，通过后再采集分区、EFI、OS 指纹、加密、RAM/KVM 与网络状态。调用前须向用户说明检查目的。',
  parameters: {
    targets: { type: 'array', items: { type: 'string' }, description: '可选的目标块设备或镜像绝对路径列表；省略时探测本机全部块设备。' },
  },
  output: {
    schema: { type: 'object', additionalProperties: true },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  },
  execute({ targets = [] }, { signal }) {
    return callRescue(['triage', ...targets], signal)
  },
})

const inspectWindows = defineTool({
  name: 'inspect_windows_boot',
  description: '只读检查 Windows EFI/BCD/休眠脏卷/BitLocker 及主机 KVM/RAM 沙盒准入条件。',
  parameters: {
    target: { type: 'string', required: true, description: '目标磁盘或镜像绝对路径' },
  },
  output: {
    schema: { type: 'object', additionalProperties: true },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  },
  execute({ target }, { signal }) {
    return callRescue(['inspect-windows', target], signal)
  },
})

const verifyWindowsSandbox = defineTool({
  name: 'verify_windows_boot_sandbox',
  description: '在独立 CoW 增量盘上以匹配真机控制器（NVMe/AHCI）启动 Windows QEMU 沙盒试开机并抓取画面 OCR。执行前须说明不会修改原盘及内存占用。',
  parameters: {
    target: { type: 'string', required: true, description: 'Windows 磁盘或镜像绝对路径' },
    bus: { type: 'string', enum: ['nvme', 'ahci'], description: '模拟磁盘控制器类型' },
    strategy: { type: 'string', enum: ['restore-efi-fallback', 'enable-storage-drivers', 'disable-problem-driver'], description: '可选的增量盘试修动作' },
    driver: { type: 'string', description: '当 strategy 为 disable-problem-driver 时填写服务名' },
    waitSeconds: { type: 'integer', description: '等待启动画面秒数，默认 25' },
    outputDir: { type: 'string', description: '可选的临时沙盒工作目录（建议容量不足时指向 writableDestinations 下的可写盘路径）' },
    keepOverlay: { type: 'boolean', description: '是否保留 CoW 增量盘，默认 false 会在结束后自动清理以节省内存/磁盘' },
  },
  output: {
    schema: { type: 'object', additionalProperties: true },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  },
  async execute({ target, bus = 'nvme', strategy, driver, waitSeconds = 25, outputDir, keepOverlay = false }, { signal }) {
    const outDir = outputDir || join(stateRoot, 'sandboxes', `win-${Date.now()}`)
    await mkdir(outDir, { recursive: true, mode: 0o700 })
    const fsInfo = await statfs(outDir)
    const freeMib = Math.floor((Number(fsInfo.bavail) * Number(fsInfo.bsize)) / (1024 * 1024))
    if (freeMib < 256) {
      throw new Error(`Sandbox outputDir ${outDir} only has ${freeMib} MiB free (< 256 MiB); pass outputDir under admission.writableDestinations`)
    }
    const args = ['sandbox-windows', target, outDir, '--bus', bus, '--wait-seconds', String(waitSeconds)]
    if (strategy) args.push('--strategy', strategy)
    if (driver) args.push('--driver', driver)
    if (keepOverlay) args.push('--keep-overlay')
    const timeoutMs = Math.max(180_000, (Number(waitSeconds) + 90) * 1000)
    return callRescue(args, signal, timeoutMs)
  },
})

const planSalvage = defineTool({
  name: 'plan_data_salvage',
  description: '只读校验坏道/受损盘与目标存放目录剩余空间，生成 ddrescue 抢救计划。',
  parameters: {
    source: { type: 'string', required: true, description: '受损源盘或源分区路径' },
    destinationDir: { type: 'string', required: true, description: '保存抢救镜像与 mapfile 的可写目录' },
  },
  output: jsonTextOutput({
    source: { type: 'string', required: true },
    destinationImage: { type: 'string', required: true },
    mapfile: { type: 'string', required: true },
    sourceBytes: { type: 'integer', required: true },
    destinationFreeBytes: { type: 'integer', required: true },
    spaceSufficient: { type: 'boolean', required: true },
    ddrescueAvailable: { type: 'boolean', required: true },
  }),
  execute({ source, destinationDir }, { signal }) {
    return callRescue(['salvage-plan', source, destinationDir], signal)
  },
})

const unlockEncrypted = defineTool({
  name: 'unlock_encrypted_volume',
  description: '使用本地密钥文件以只读方式解锁 LUKS 或 BitLocker 卷（只传路径，不读取或回显密钥）。',
  parameters: {
    type: { type: 'string', enum: ['luks', 'bitlocker'], required: true },
    keyfile: { type: 'string', required: true, description: '仅当前用户可读（0600）的密钥文件绝对路径' },
    device: { type: 'string', required: true, description: '加密分区设备路径' },
    mountPoint: { type: 'string', required: true, description: '只读挂载目标路径' },
  },
  output: {
    schema: { type: 'object', additionalProperties: true },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  },
  execute({ type, keyfile, device, mountPoint }, { signal }) {
    return callRescue(['unlock-volume', '--type', type, '--keyfile', keyfile, device, mountPoint], signal)
  },
})

const commitPhysical = defineTool({
  name: 'commit_physical_repair',
  description: 'Tier 2 高危物理盘落盘：应用已验证的非临时修改并生成备份与回滚脚本，写完强制恢复只读锁。触发 DSH 人工审批卡片。',
  parameters: {
    repairId: { type: 'string', required: true, description: '已通过沙盒验证的修复编号' },
    manifestPath: { type: 'string', required: true, description: '变更清单 JSON 路径' },
    backupDir: { type: 'string', required: true, description: '备份与回滚脚本输出目录' },
    impactSummary: { type: 'string', required: true, description: '向用户明确展示的改动对象、可能影响与回滚方式' },
    dryRun: { type: 'boolean', description: '是否仅模拟检查不实际落盘' },
  },
  output: {
    schema: { type: 'object', additionalProperties: true },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  },
  execute({ repairId, manifestPath, backupDir, dryRun = false }, { signal }) {
    const args = [
      'commit-repair',
      '--repair-id', repairId,
      '--confirm-token', `CONFIRM:${repairId}`,
      '--manifest', manifestPath,
      '--backup-dir', backupDir,
    ]
    if (dryRun) args.push('--dry-run')
    return callRescue(args, signal)
  },
})

const readTelemetry = defineTool({
  name: 'read_aipe_telemetry',
  description: '只读查询当前后台沙盒或体检任务的实时阶段与进度遥测。',
  parameters: {},
  output: {
    schema: { type: 'object', additionalProperties: true },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  },
  async execute() {
    const dir = join(stateRoot, 'telemetry')
    try {
      const files = (await readdir(dir)).filter(f => f.endsWith('.json')).sort().slice(-10)
      const jobs = await Promise.all(files.map(async f => JSON.parse(await readFile(join(dir, f), 'utf8'))))
      return { jobs }
    } catch {
      return { jobs: [] }
    }
  },
})

const exportReport = defineTool({
  name: 'export_repair_report',
  description: '导出可审计的 Markdown 与 JSON 维修工单报告。',
  parameters: {
    inputJsonPath: { type: 'string', required: true, description: '诊断或修复结果 JSON 路径' },
    reportId: { type: 'string', description: '可选自定义报告编号' },
  },
  output: jsonTextOutput({
    reportId: { type: 'string', required: true },
    markdown: { type: 'string', required: true },
    json: { type: 'string', required: true },
  }),
  execute({ inputJsonPath, reportId }, { signal }) {
    const args = ['export-report']
    if (reportId) args.push('--report-id', reportId)
    args.push(inputJsonPath)
    return callRescue(args, signal)
  },
})

export const rescueTools = [
  hardwareTriage,
  inspectWindows,
  verifyWindowsSandbox,
  planSalvage,
  unlockEncrypted,
  commitPhysical,
  readTelemetry,
  exportReport,
]

export function registerTier2ApprovalGate(ctx) {
  if (typeof ctx.on !== 'function') return () => {}
  return ctx.on('tools/pre-execute', async (exec, next) => {
    if (exec?.name === 'commit_physical_repair') {
      const args = exec.arguments || exec.args || {}
      const repairId = String(args.repairId || 'unknown')
      const backupDir = String(args.backupDir || '未指定')
      const impact = String(args.impactSummary || '将写入物理存储设备或引导配置')
      const zhReason = [
        `即将执行物理盘写入（修复编号: ${repairId}）。`,
        `操作影响：${impact}`,
        `备份目录：${backupDir}（写后将强制恢复块设备只读锁定）。`,
      ].join('\n\n')
      const enReason = [
        `Physical disk commit requested (repairId: ${repairId}).`,
        `Impact: ${impact}`,
        `Backup directory: ${backupDir} (read-only lock will be restored afterwards).`,
      ].join('\n\n')
      return {
        kind: 'ask',
        reason: `Tier 2 physical disk commit (${repairId})`,
        displayReason: { zh: zhReason, en: enReason },
      }
    }
    return next()
  })
}
