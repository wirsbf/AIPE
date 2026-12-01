/** AIPE DSH Client Plugin: tool call visualizers, live telemetry sidebar tab, and safety badge. */
window.__ModuleLoader__.load({
  id: '@aipe/dsh-repair',
  meta() {
    return {
      stylesheets: {
        'style.css': {
          text: () => [
            '[data-aipe-badge] { position: fixed; bottom: 10px; right: 14px; z-index: 40; font-size: 11px; padding: 4px 10px; border-radius: 999px; background: rgba(12, 18, 30, 0.78); color: #cbd5e1; border: 1px solid rgba(56, 189, 248, 0.28); backdrop-filter: blur(8px); pointer-events: none; }',
            '[data-aipe-tool-card] { border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 8px; padding: 8px 10px; font-size: 12px; margin: 4px 0; }',
            '[data-aipe-tool-header] { display: flex; justify-content: space-between; align-items: center; gap: 8px; cursor: pointer; font-weight: 500; }',
            '[data-aipe-tool-body] { margin-top: 6px; white-space: pre-wrap; font-family: monospace; font-size: 11px; opacity: 0.9; max-height: 280px; overflow: auto; }',
            '[data-aipe-sidebar] { padding: 14px; font-size: 13px; line-height: 1.55; }',
            '[data-aipe-sidebar] h3 { margin: 0 0 10px; font-size: 14px; }',
            '[data-aipe-sidebar] ul { margin: 8px 0 0; padding-left: 18px; }',
          ].join('\n'),
        },
      },
    }
  },
  factory(require) {
    const React = require('react')
    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        const TAB_ID = '@aipe/dsh-repair-tool/status'
        const TOOL_LABELS = {
          hardware_triage: 'AIPE 硬件与系统只读体检',
          inspect_linux_boot_failure: 'Linux 启动故障只读取证',
          verify_linux_boot_repair: 'Linux 增量盘沙盒试修验机',
          inspect_windows_boot: 'Windows 启动只读检测',
          verify_windows_boot_sandbox: 'Windows 防假蓝屏沙盒试开机',
          plan_data_salvage: '坏道与数据抢救空间规划',
          unlock_encrypted_volume: '加密卷只读解锁',
          commit_physical_repair: '物理盘事务级落盘',
          read_aipe_telemetry: '读取沙盒实时遥测',
          export_repair_report: '导出维修工单报告',
        }

        ctx.effect(() => ctx.locale.register('aipeRepair', {
          zh: {
            roBadge: 'AIPE 只读守护已激活',
            tabTitle: 'AIPE 救援面板',
            stagePreparing: '准备参数',
            stageRunning: '执行中',
            stageDone: '已完成',
            stageError: '失败',
            sidebarHeading: 'AIPE 救援工作台状态',
            sidebarIntro: '当前会话采用 Agent-First 维修模式，物理磁盘由内核规则默认保持只读保护。',
            sidebarRulesTitle: '核心保护机制',
            ruleStage0: 'Stage 0 零挂载健康熔断：发现 SMART/IO 错误即禁挂禁写',
            ruleSandbox: 'Tier 1 增量盘试修：所有启动验证均在独立 CoW 增量盘执行',
            ruleCommit: 'Tier 2 事务级落盘：必须人工审批，写后强制恢复 RO=1',
            ruleSecrets: '凭据隔离：密码/恢复密钥仅以路径传入本地工具，不进上下文',
          },
          en: {
            roBadge: 'AIPE Read-Only Guard Active',
            tabTitle: 'AIPE Rescue Status',
            stagePreparing: 'Preparing',
            stageRunning: 'Running',
            stageDone: 'Done',
            stageError: 'Failed',
            sidebarHeading: 'AIPE Rescue Status',
            sidebarIntro: 'Agent-First repair session with kernel-level read-only protection on local disks.',
            sidebarRulesTitle: 'Active Safety Guarantees',
            ruleStage0: 'Stage 0 zero-mount SMART/IO circuit breaker',
            ruleSandbox: 'Tier 1 isolated CoW overlay sandbox verification',
            ruleCommit: 'Tier 2 transactional commit with mandatory approval & RO restore',
            ruleSecrets: 'Credential isolation via local file paths only',
          },
        }))

        const renderToolView = (toolName) => (props) => {
          const { phase, block, t = (key) => key } = props
          const [open, setOpen] = React.useState(false)
          const isError = phase === 'result' && Boolean(block?.isError || block?.error)
          const statusLabel = phase === 'preparing'
            ? t('stagePreparing')
            : phase === 'start'
              ? t('stageRunning')
              : isError ? t('stageError') : t('stageDone')

          const argsObj = typeof block?.args === 'function' ? block.args() : (block?.args || {})
          const summaryHint = argsObj?.target || argsObj?.image || argsObj?.device || argsObj?.repairId || ''
          const detailText = phase === 'result'
            ? (typeof block?.text === 'string' ? block.text : JSON.stringify(block?.result ?? block, null, 2))
            : JSON.stringify(argsObj, null, 2)

          return React.createElement(
            'div',
            { 'data-aipe-tool-card': toolName, 'data-phase': phase },
            React.createElement(
              'div',
              {
                'data-aipe-tool-header': '',
                onClick: () => setOpen((prev) => !prev),
              },
              React.createElement('span', null, `${TOOL_LABELS[toolName] || toolName}${summaryHint ? ` · ${summaryHint}` : ''}`),
              React.createElement('span', null, statusLabel),
            ),
            open && detailText
              ? React.createElement('pre', { 'data-aipe-tool-body': '' }, detailText)
              : null,
          )
        }

        ctx.slots.inject('tool.call.toolview', function* () {
          for (const toolName of Object.keys(TOOL_LABELS)) {
            yield ctx.slots.register({
              name: 'tool.call.toolview',
              key: toolName,
              locale: 'aipeRepair',
            }, renderToolView(toolName))
          }
        })

        const registerRightTab = (svc) => {
          if (!svc || typeof svc.register !== 'function') return () => {}
          return svc.register({
            id: TAB_ID,
            kind: 'aipe-rescue-status',
            priority: 'extension',
            title: () => 'AIPE 状态',
            guide: [{ title: 'AIPE 救援状态', description: '查看只读保护与沙盒安全规则' }],
          })
        }
        if (typeof ctx.inject === 'function') {
          ctx.inject(['sidebarRightTabs'], (rctx) => {
            rctx.effect(() => registerRightTab(rctx.sidebarRightTabs))
          })
        } else {
          const sidebarRightTabs = ctx.get?.('sidebarRightTabs') ?? ctx.sidebarRightTabs
          ctx.effect(() => registerRightTab(sidebarRightTabs))
        }

        ctx.slots.inject('sidebar.right.pane.tab', () => ctx.slots.register({
          name: 'sidebar.right.pane.tab',
          key: TAB_ID,
          locale: 'aipeRepair',
        }, ({ t }) => React.createElement(
          'div',
          { 'data-aipe-sidebar': '' },
          React.createElement('h3', null, t('sidebarHeading')),
          React.createElement('p', null, t('sidebarIntro')),
          React.createElement('strong', null, t('sidebarRulesTitle')),
          React.createElement(
            'ul',
            null,
            React.createElement('li', null, t('ruleStage0')),
            React.createElement('li', null, t('ruleSandbox')),
            React.createElement('li', null, t('ruleCommit')),
            React.createElement('li', null, t('ruleSecrets')),
          ),
        )))

        ctx.slots.inject('shell.overlay', () => ctx.slots.register({
          name: 'shell.overlay',
          id: 'aipe-ro-badge',
          locale: 'aipeRepair',
        }, ({ t }) => React.createElement('div', { 'data-aipe-badge': '' }, t('roBadge'))))
      },
    }
  },
})
