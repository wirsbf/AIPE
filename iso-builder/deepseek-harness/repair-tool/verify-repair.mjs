import { execFile } from 'node:child_process'
import { lstat, mkdir, mkdtemp, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { defineTool } from '@deepseek-ai/dsh-tools'

export const inject = ['tools']

const run = promisify(execFile)
const images = ['fstab', 'grub', 'initramfs']
const strategies = ['mount-nofail', 'disable-mount', 'restore-kernel-path', 'regenerate-grub',
  'restore-root-partuuid', 'rebuild-initramfs']

function repairTool(inspect) {
  return defineTool({
    name: inspect ? 'inspect_linux_boot_failure' : 'verify_linux_boot_repair',
    description: inspect
      ? '启动一份 QEMU 测试镜像，自动识别故障，并从只读证据返回可用修复方案。'
      : '自动识别 Linux 启动故障，在独立 QEMU 增量盘应用试修，并验证二次启动和基础镜像哈希。',
    parameters: {
      image: {
        type: 'string', required: true, enum: images,
        description: '已在 QEMU 共享的测试镜像名。故障类型由工具识别。',
      },
      ...(inspect ? {} : { strategy: {
        type: 'string', enum: strategies,
        description: '从诊断结果提供的方案中选择。省略时使用推荐方案。',
      } }),
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          passed: { type: 'boolean', required: true },
          resultDirectory: { type: 'string', required: true },
          summary: { type: 'string', required: true },
        },
      },
      render: (_args, result) => [{
        type: 'text',
        text: `${result.passed ? '验证通过' : '验证失败'}\n结果目录 ${result.resultDirectory}\n${result.summary}`,
      }],
    },
    async execute({ image, strategy }, { signal }) {
      const base = `/run/aipe-fixtures/${image}-fixture.qcow2`
      const fixture = await lstat(base).catch(error => {
        if (error.code === 'ENOENT') throw new Error(`当前会话没有挂载 ${image} 的 AIPE 测试镜像`)
        throw error
      })
      if (!fixture.isFile()) throw new Error('AIPE 测试镜像必须是普通文件')

      const state = process.env.XDG_STATE_HOME || join(homedir(), '.local', 'state')
      const root = join(state, 'aipe')
      await mkdir(root, { recursive: true, mode: 0o700 })
      const resultDirectory = await mkdtemp(join(root, `harness-${image}-`))
      const options = inspect ? ['--inspect-only'] : strategy ? ['--strategy', strategy] : []
      let log
      let passed = false
      try {
        const { stdout, stderr } = await run('/usr/bin/timeout', [
          '--kill-after=5s', '10m', '/usr/local/bin/aipe-linux-mvp',
          '--case', 'auto', ...options, base, join(resultDirectory, 'run'),
        ], { signal, maxBuffer: 1_000_000, env: { PATH: '/usr/local/bin:/usr/bin:/bin', LANG: 'C.UTF-8' } })
        log = stdout + stderr
        passed = stdout.split('\n').includes(inspect ? 'AIPE_INSPECTION_PASS' : 'AIPE_AUTO_MVP_PASS')
      } catch (error) {
        log = (error.stdout ?? '') + (error.stderr || error.message)
      }
      await writeFile(join(resultDirectory, 'harness.log'), log, { mode: 0o600 })
      signal?.throwIfAborted()
      return { passed, resultDirectory, summary: log.trim().slice(-2500) }
    },
  })
}

export function apply(ctx) {
  ctx.tools.register(repairTool(true))
  ctx.tools.register(repairTool(false))
}
