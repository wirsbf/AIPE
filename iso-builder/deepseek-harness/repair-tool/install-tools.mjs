import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { defineTool } from '@deepseek-ai/dsh-tools'

const run = promisify(execFile)
const installer = '/usr/local/lib/aipe/aipe-install'
const platforms = ['debian', 'windows']

async function invoke(args, signal) {
  try {
    const { stdout } = await run(installer, args, { signal, timeout: 50_000, maxBuffer: 256_000 })
    return JSON.parse(stdout)
  } catch (error) {
    signal?.throwIfAborted()
    throw new Error(error.stderr?.trim() || error.message)
  }
}

function output(properties) {
  return {
    schema: { type: 'object', additionalProperties: false, properties },
    render: (_args, result) => [{ type: 'text', text: JSON.stringify(result, null, 2) }],
  }
}

const inspect = defineTool({
  name: 'inspect_installation_iso',
  description: '只读识别 Debian amd64 或 Windows 安装 ISO 的文件布局。Windows 返回 ISO 内的 WIM 或 ESD 路径。',
  parameters: { iso: { type: 'string', required: true, description: '用户选定的本地 ISO 绝对路径' } },
  output: output({
    iso: { type: 'string', required: true },
    system: { type: 'string', enum: platforms, required: true },
    windowsImage: { type: 'string' },
  }),
  execute({ iso }, { signal }) {
    return invoke(['inspect-iso', '--', iso], signal)
  },
})

const editions = defineTool({
  name: 'list_windows_install_editions',
  description: '只读列出已挂载安装介质或现有文件中的 Windows WIM/ESD 版本和对应索引。',
  parameters: { image: { type: 'string', required: true, description: '用户选定或已只读挂载的本地 WIM/ESD 文件绝对路径' } },
  output: output({
    image: { type: 'string', required: true },
    editions: { type: 'array', required: true, items: {
      type: 'object', additionalProperties: false,
      properties: { index: { type: 'integer', required: true }, name: { type: 'string', required: true } },
    } },
  }),
  execute({ image }, { signal }) {
    return invoke(['inspect-editions', '--', image], signal)
  },
})

const jobOutput = output({
  jobId: { type: 'string', required: true },
  state: { type: 'string', enum: ['starting', 'running', 'installed', 'exited', 'failed', 'interrupted'], required: true },
  system: { type: 'string', enum: platforms, required: true },
  iso: { type: 'string', required: true },
  output: { type: 'string', required: true },
  disk: { type: 'string', required: true },
  log: { type: 'string', required: true },
  serialLog: { type: 'string' },
  debianCompletionMarker: { type: 'boolean' },
  screenText: { type: 'string' },
  error: { type: 'string' },
})

const start = defineTool({
  name: 'start_vm_installation',
  description: '按你提供的安装参数启动一次 QEMU 无人值守安装并返回任务编号。写入目标是指定目录中的全新虚拟磁盘。',
  parameters: {
    system: { type: 'string', enum: platforms, required: true, description: '根据安装介质检查结果和用户要求选择的系统' },
    iso: { type: 'string', required: true, description: '安装 ISO 的绝对路径' },
    output: { type: 'string', required: true, description: '新建虚拟机输出目录的绝对路径，父目录须存在' },
    passwordFile: { type: 'string', required: true, description: '用户明确提供的本地密码文件绝对路径，只传路径' },
    username: { type: 'string', description: '新来宾账户名，省略时使用 aipe' },
    diskGib: { type: 'integer', description: '来宾虚拟磁盘容量，单位 GiB，省略时使用 80' },
    windowsIndex: { type: 'integer', description: 'Windows 必填，用户选择的安装版本索引' },
    windowsProductKeyFile: { type: 'string', description: '用户可选提供的本地产品密钥文件绝对路径，只传路径' },
  },
  output: jobOutput,
  execute(args, { signal }) {
    const options = [`--password-file=${args.passwordFile}`]
    if (args.username !== undefined) options.push(`--user=${args.username}`)
    if (args.diskGib !== undefined) options.push(`--disk-gib=${args.diskGib}`)
    if (args.windowsIndex !== undefined) options.push(`--windows-index=${args.windowsIndex}`)
    if (args.windowsProductKeyFile !== undefined) options.push(`--windows-product-key-file=${args.windowsProductKeyFile}`)
    return invoke(['start', ...options, '--', args.system, args.iso, args.output], signal)
  },
})

const observe = defineTool({
  name: 'observe_vm_installation',
  description: '读取已启动的安装任务状态、Debian 串口完成信号和当前来宾画面 OCR。Windows 进程退出本身没有完成证明。',
  parameters: {
    jobId: { type: 'string', required: true, description: '由启动工具返回的任务编号' },
    waitSeconds: { type: 'integer', description: '等待新状态的秒数，范围 0–30，默认立即查询' },
  },
  output: jobOutput,
  execute({ jobId, waitSeconds = 0 }, { signal }) {
    return invoke(['observe', `--wait-seconds=${waitSeconds}`, '--', jobId], signal)
  },
})

export const installationTools = [inspect, editions, start, observe]
