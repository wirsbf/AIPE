import { execFile } from 'node:child_process'
import { lstat, mkdir, mkdtemp, readFile, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { basename, isAbsolute, join } from 'node:path'
import { promisify } from 'node:util'
import { defineTool } from '@deepseek-ai/dsh-tools'
import { installationTools } from './install-tools.mjs'
import { registerTier2ApprovalGate, rescueTools } from './rescue-tools.mjs'
import { registerAipeSkills } from './skills.mjs'

export const inject = ['tools']

const run = promisify(execFile)
const fixtures = new Set(['fstab', 'grub', 'initramfs'])
const cases = new Map([
  ['mount-nofail', 'fstab'], ['disable-mount', 'fstab'],
  ['restore-kernel-path', 'grub'], ['regenerate-grub', 'grub'],
  ['restore-root-partuuid', 'initramfs'], ['rebuild-initramfs', 'initramfs'],
])
const root = join(process.env.XDG_STATE_HOME || join(homedir(), '.local', 'state'), 'aipe')

async function checkImage(reference) {
  const isFixture = fixtures.has(reference)
  const path = isFixture ? `/run/aipe-fixtures/${reference}-fixture.qcow2` : reference
  if (!isAbsolute(path) || !path.endsWith('.qcow2')) throw new Error('请输入独立 QCOW2 文件的绝对路径')
  const info = await lstat(path).catch(error => {
    if (error.code === 'ENOENT') {
      if (isFixture) {
        throw new Error(`演练样本镜像 ${path} 未挂载（仅在附带 aipe_fixtures 的 QEMU 工作台预览下提供）；当前环境请先用 hardware_triage 查看真实设备，或传入用户磁盘/QCOW2 的绝对路径`)
      }
      throw new Error(`找不到镜像 ${path}`)
    }
    throw error
  })
  if (!info.isFile()) throw new Error('镜像必须是普通 QCOW2 文件')
  return path
}

async function sandbox(prefix, options, image, marker, signal) {
  await mkdir(root, { recursive: true, mode: 0o700 })
  const resultDirectory = await mkdtemp(join(root, prefix))
  const folder = join(resultDirectory, 'run')
  let log
  let passed = false
  try {
    const { stdout, stderr } = await run('/usr/bin/timeout', [
      '--kill-after=5s', '10m', '/usr/local/bin/aipe-linux-mvp', ...options, image, folder,
    ], { signal, maxBuffer: 1_000_000, env: { PATH: '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', LANG: 'C.UTF-8' } })
    log = stdout + stderr
    passed = stdout.split('\n').includes(marker)
  } catch (error) {
    log = (error.stdout ?? '') + (error.stderr || error.message)
  }
  await writeFile(join(resultDirectory, 'harness.log'), log, { mode: 0o600 })
  signal?.throwIfAborted()
  return { passed, resultDirectory, summary: log.trim().slice(-3500) }
}

function output(withInspection = false) {
  return {
    schema: {
      type: 'object', additionalProperties: false,
      properties: {
        passed: { type: 'boolean', required: true },
        resultDirectory: { type: 'string', required: true },
        summary: { type: 'string', required: true },
        ...(withInspection ? { inspectionId: { type: 'string' } } : {}),
      },
    },
    render: (_args, result) => [{ type: 'text', text: [
      result.passed ? '完成' : '失败',
      ...(result.inspectionId ? [`取证编号 ${result.inspectionId}`] : []),
      `结果目录 ${result.resultDirectory}`, result.summary,
    ].join('\n') }],
  }
}

const inspect = defineTool({
  name: 'inspect_linux_boot_failure',
  description: '启动只读 QCOW2 的独立增量盘，采集串口、fstab、GRUB 启动条目和磁盘标识。调用前须向用户说明检查内容。',
  parameters: {
    image: { type: 'string', required: true, description: '用户选定的独立 QCOW2 绝对路径；仅当 /run/aipe-fixtures 已挂载时接受样本名 fstab、grub、initramfs。' },
  },
  output: output(true),
  async execute({ image }, { signal }) {
    const base = await checkImage(image)
    const result = await sandbox('harness-inspect-', ['--collect-evidence', '--timeout', '75'], base,
      'AIPE_EVIDENCE_COLLECTED', signal)
    if (!result.passed) return result
    const evidence = JSON.parse(await readFile(join(result.resultDirectory, 'run', 'evidence.json'), 'utf8'))
    await writeFile(join(result.resultDirectory, 'source.json'), JSON.stringify({ base, hash: evidence.base_sha256 }), { mode: 0o600 })
    return { ...result, inspectionId: basename(result.resultDirectory), summary: JSON.stringify(evidence, null, 2) }
  },
})

const repair = defineTool({
  name: 'verify_linux_boot_repair',
  description: '按你指定的修复动作和目标在独立增量盘试修，并验证二次启动、原故障复现和基础镜像哈希。执行前须向用户说明试修策略且不改原盘。',
  parameters: {
    inspectionId: { type: 'string', required: true, description: '同一镜像的只读取证编号' },
    strategy: { type: 'string', enum: [...cases.keys()], required: true, description: '根据证据和用户要求选定的动作' },
    target: { type: 'string', required: true, description: 'fstab 动作为挂载点，GRUB 动作为存在的 /boot/vmlinuz 路径，initramfs 动作为实际根分区 GPT PARTUUID' },
  },
  output: output(),
  async execute({ inspectionId, strategy, target }, { signal }) {
    if (!/^harness-inspect-[A-Za-z0-9]{6}$/.test(inspectionId)) throw new Error('需要有效的只读取证编号')
    const { base, hash } = JSON.parse(await readFile(join(root, inspectionId, 'source.json'), 'utf8'))
    const bootCase = cases.get(strategy)
    if (!bootCase || !target || !/^[a-f\d]{64}$/.test(hash)) throw new Error('需要有效的动作、目标和取证记录')
    return sandbox('harness-repair-', ['--case', bootCase, '--strategy', strategy, `--target=${target}`,
      '--expected-sha256', hash], await checkImage(base), `AIPE_${bootCase.toUpperCase()}_MVP_PASS`, signal)
  },
})

export function apply(ctx) {
  ctx.tools.register(inspect)
  ctx.tools.register(repair)
  for (const tool of installationTools) ctx.tools.register(tool)
  for (const tool of rescueTools) ctx.tools.register(tool)
  registerAipeSkills(ctx)
  registerTier2ApprovalGate(ctx)
}
