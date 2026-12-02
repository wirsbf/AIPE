import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'

const here = dirname(fileURLToPath(import.meta.url))
const repo = join(here, '..')
const toolDir = join(repo, 'iso-builder/deepseek-harness/repair-tool')

// Test 1: Load host rescue-tools.mjs + skills.mjs using a minimal mock of @deepseek-ai/dsh-tools
const registeredTools = []
const registeredSkills = []
const listeners = new Map()

const mockCtx = {
  tools: { register: t => registeredTools.push(t) },
  skills: { register: s => registeredSkills.push(s) },
  get: name => (name === 'skills' ? mockCtx.skills : undefined),
  on: (event, fn) => {
    listeners.set(event, fn)
    return () => listeners.delete(event)
  },
}

// Verify skills.mjs against upstream @deepseek-ai/dsh-skill validateDefinition contract
const { registerAipeSkills } = await import(join(toolDir, 'skills.mjs'))
registerAipeSkills(mockCtx)
assert.equal(registeredSkills.length, 7)
for (const s of registeredSkills) {
  assert.match(s.name, /^[a-z0-9]+(?:-[a-z0-9]+)*$/)
  assert.equal(typeof s.description, 'string')
  assert.ok(s.description.length > 0)
  assert.equal(typeof s.source, 'string')
  assert.ok(s.source.length > 0)
  assert.equal(s.invocation?.modelInvocable, true)
  assert.equal(s.invocation?.userInvocable, true)
  assert.equal(typeof s.content, 'string')
  assert.ok(s.content.includes(s.name))
  assert.equal('load' in s, false)
}

// Verify rescue-tools.mjs without needing external @deepseek-ai/dsh-tools package
const rescueSrc = (await readFile(join(toolDir, 'rescue-tools.mjs'), 'utf8'))
  .replace("import { defineTool } from '@deepseek-ai/dsh-tools'", 'const defineTool = x => x')
const modUrl = `data:text/javascript;base64,${Buffer.from(rescueSrc).toString('base64')}`
const { rescueTools, registerTier2ApprovalGate } = await import(modUrl)
for (const t of [...rescueTools, ...Object.values(registeredTools)]) mockCtx.tools.register(t)
registerTier2ApprovalGate(mockCtx)

assert.equal(registeredTools.length, 8)
const winSbxTool = registeredTools.find(t => t.name === 'verify_windows_boot_sandbox')
assert.ok(winSbxTool?.parameters?.outputDir)
assert.ok(winSbxTool?.parameters?.keepOverlay)
// Every object schema exported by rescue-tools must explicitly declare additionalProperties
for (const fileName of ['rescue-tools.mjs', 'verify-repair.mjs', 'install-tools.mjs']) {
  const src = await readFile(join(toolDir, fileName), 'utf8')
  assert.equal(/schema:\s*\{\s*type:\s*'object'\s*\}/.test(src), false, `Bare object schema without additionalProperties in ${fileName}`)
}
const preExec = listeners.get('tools/pre-execute')
assert.equal(typeof preExec, 'function')

// Non-Tier2 tool passes through
let passedNext = false
const passDecision = await preExec({ name: 'hardware_triage', arguments: {} }, async () => {
  passedNext = true
  return { kind: 'allow' }
})
assert.equal(passedNext, true)
assert.equal(passDecision.kind, 'allow')

// Tier 2 commit_physical_repair MUST trigger 'ask' approval card with zh/en displayReason
const askDecision = await preExec({
  name: 'commit_physical_repair',
  arguments: { repairId: 'rep-99', backupDir: '/tmp/bkp', impactSummary: 'Modify /etc/fstab' },
}, async () => ({ kind: 'allow' }))
assert.equal(askDecision.kind, 'ask')
assert.ok(askDecision.displayReason.zh.includes('rep-99'))
assert.ok(askDecision.displayReason.zh.includes('Modify /etc/fstab'))

// Test 2: Load client.js using a mocked window.__ModuleLoader__ + React
let loadedClient = null
const clientCode = await readFile(join(toolDir, 'client.js'), 'utf8')
const fakeReact = { createElement: (tag, props, ...children) => ({ tag, props, children }), useState: init => [init, () => {}] }
const sandbox = {
  window: {
    __ModuleLoader__: {
      load(def) { loadedClient = def },
    },
  },
}
vm.runInNewContext(clientCode, sandbox)
assert.ok(loadedClient)
assert.equal(loadedClient.id, '@aipe/dsh-repair')
assert.ok(loadedClient.meta().stylesheets['style.css'].text().includes('[data-aipe-badge]'))

const slotInjects = []
const slotRegs = []
const sidebarTabs = []
const locales = []
const injectedDeps = []
const factoryRes = loadedClient.factory(id => (id === 'react' ? fakeReact : {}))
const clientCtx = {
  effect: fn => fn(),
  inject: (deps, fn) => {
    injectedDeps.push(...deps)
    return fn({
      effect: fn2 => fn2(),
      sidebarRightTabs: { register: tab => sidebarTabs.push(tab) },
    })
  },
  locale: { register: (ns, dict) => locales.push({ ns, dict }) },
  slots: {
    inject: (name, fn) => {
      slotInjects.push(name)
      const iter = fn()
      if (iter && typeof iter[Symbol.iterator] === 'function') {
        for (const item of iter) slotRegs.push(item)
      } else if (iter) {
        slotRegs.push(iter)
      }
    },
    register: (spec, render) => ({ spec, render }),
  },
}
factoryRes.apply(clientCtx)

assert.ok(slotInjects.includes('tool.call.toolview'))
assert.ok(slotInjects.includes('sidebar.right.pane.tab'))
assert.ok(slotInjects.includes('shell.overlay'))
assert.ok(injectedDeps.includes('sidebarRightTabs'))
assert.equal(sidebarTabs.length, 1)
assert.equal(locales[0].ns, 'aipeRepair')
const toolViews = slotRegs.filter(r => r.spec.name === 'tool.call.toolview')
assert.ok(toolViews.length >= 10)
// Regression check: non-iterable useDisclosure object from upstream DSH must not throw TypeError
const rendered = toolViews[0].render({ phase: 'result', block: { text: 'ok' }, useDisclosure: () => ({ open: false }), t: k => k })
assert.equal(rendered.tag, 'div')

console.log('DSH_PLUGIN_TESTS_OK')
