import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { CheckView, ParallelRow, RunView } from '../types'

const PANE = 'delegate'
const TITLE = 'Delegate · opencode'
const POLL_MS = 1500
const TAIL_BYTES = 8000
const BIG_EDIT_LINES = 60 // default; a project overrides it with "big_edit_lines" in .delegate/config.json
const CODE = /\.(py|ts|tsx|js|jsx|mjs|go|rs|java|kt|swift|rb|php|c|h|cc|cpp|cs|html|css|scss|sql|sh)$/

const run = atom({ plugin: 'delegate', key: 'run' } as const, null, { shape: 'run-3' })
const toasted = atom({ plugin: 'delegate', key: 'toasted' } as const, null, { shape: 'toasted-1' })
// Session state: `/delegate pause` turns the big-edit guard off in this session only.
const paused = atom({ plugin: 'delegate', key: 'paused' } as const, false, { shape: 'paused-1' })
// Lines of code Claude wrote directly to each project file this session; a new delegated run starts it again.
const written = atom({ plugin: 'delegate', key: 'written' } as const, {}, { shape: 'written-1' })

const WORKFLOW = [
  'Delegation workflow (standing preference of this user).',
  'Claude plans and reviews; opencode does the token-heavy work: writing or changing more than about 60 lines of code,',
  'documentation, bulk or mechanical edits.',
  '1. Write the step in the project PLAN.md: exact spec, a "**Files you may edit:**" line with backticked paths,',
  '   function signatures, where code goes. Write failing acceptance tests in tests/ first. In a project without',
  '   .delegate/, run `delegate init --root <project>` once.',
  '2. Start the run yourself, without asking: `delegate run <N> --root <project>` with Bash in the background.',
  '   The user watches it live in the "Delegate · opencode" panel; do not poll it.',
  '3. When it finishes, read its check summary (tests unchanged, allowed files, suite, report, headings) and the diff',
  '   (`delegate diff <N> --root <project>`), then review what a program cannot: the diff against the intent of the',
  '   spec, edge cases, real data, and UI in a browser.',
  '4. Fix small findings directly; send larger ones back as a new step. Small fixes Claude may write itself.',
  'Commits and pushes still need the user\'s own words.',
].join('\n')

type Current = {
  run_id?: string
  step?: string
  status?: string
  model?: string
  started?: string
  ended?: string | null
  log?: string
  stopped_because?: string | null
  provider_error?: string | null
  elapsed_seconds?: number | null
  usage?: { turns?: number; tokens?: number; cost?: number } | null
  check?: {
    passed?: boolean
    tests_unchanged?: boolean
    outside_allowed?: string[]
    report_found?: boolean
    headings_removed?: string[]
    suite?: { passed?: boolean; ran?: number | null; summary?: string }
    diff_stat?: Record<string, [number, number]>
  } | null
}

function checkView(check: Current['check']): CheckView | null {
  if (!check) return null
  const problems: string[] = []
  if (check.tests_unchanged === false) problems.push('tests were changed')
  if (check.outside_allowed?.length) problems.push(`outside the allowed files: ${check.outside_allowed.join(', ')}`)
  if (check.suite && check.suite.passed === false) problems.push(`suite: ${check.suite.summary ?? 'failed'}`)
  if (check.report_found === false) problems.push('no report in the Progress log')
  if (check.headings_removed?.length) problems.push(`headings removed: ${check.headings_removed.length}`)
  const suite = check.suite ? `${check.suite.summary ?? ''}${check.suite.ran != null ? ` (${check.suite.ran} tests)` : ''}` : ''
  const stat = check.diff_stat ?? {}
  const files = Object.keys(stat)
  const added = files.reduce((sum, file) => sum + (stat[file]?.[0] ?? 0), 0)
  const removed = files.reduce((sum, file) => sum + (stat[file]?.[1] ?? 0), 0)
  const diff = files.length ? `+${added} -${removed} in ${files.length} file${files.length === 1 ? '' : 's'}` : null
  return { passed: check.passed === true, problems, suite, diff, files }
}

// Steps running in their own git worktree (`delegate run N --worktree`): one row each.
// The header's numbers: `38s · 14k tok · $0.00`. A running step counts from its start.
function headerNumbers(view: RunView, nowMs: number): string {
  const started = Date.parse(view.started)
  const seconds = view.elapsed ?? (view.status === 'running' && !Number.isNaN(started)
    ? Math.max(0, (nowMs - started) / 1000) : null)
  const parts: string[] = []
  if (seconds !== null) {
    const whole = Math.round(seconds)
    parts.push(whole < 60 ? `${whole}s`
      : whole < 3600 ? `${Math.floor(whole / 60)}m ${whole % 60}s`
      : `${Math.floor(whole / 3600)}h ${Math.floor((whole % 3600) / 60)}m`)
  }
  if (view.usage) {
    const tokens = view.usage.tokens
    parts.push(`${tokens >= 1000 ? `${Math.round(tokens / 1000)}k` : tokens} tok`, `$${view.usage.cost.toFixed(2)}`)
  }
  return parts.length ? ` · ${parts.join(' · ')}` : ''
}

async function worktreeRows($: EngineInterface, root: string): Promise<ParallelRow[]> {
  const project = root.split('/.delegate/worktrees/')[0]
  const folder = `${project}/.delegate/worktrees`
  const entries = await $.fs.list(folder).catch(() => [])
  const rows: ParallelRow[] = []
  for (const entry of entries) {
    if (entry.kind !== 'dir' || `${folder}/${entry.name}` === root) continue
    const text = await $.fs.read(`${folder}/${entry.name}/.delegate/current.json`).catch(() => null)
    if (!text) continue
    try {
      const state = JSON.parse(text) as Current
      if (state.status === 'running') {
        rows.push({ step: state.step ?? '?', status: state.status, model: state.model ?? '' })
      }
    } catch {
      // a half-written file: the next poll reads it
    }
  }
  return rows
}

let home: string | null = null
let lastToast: string | null = null

// The session's own project wins; the global pointer lets a session follow a run in another project.
async function findRoot($: EngineInterface): Promise<string> {
  const cwd = await $.session.cwd()
  const own = await $.fs.stat(`${cwd}/.delegate/current.json`).catch(() => null)
  if (own && own.kind === 'file') return cwd
  if (home === null) {
    const printed = await $.process.run(['printenv', 'HOME']).catch(() => null)
    home = printed && printed.exitCode === 0 ? printed.stdout.trim() : ''
  }
  if (home) {
    const pointer = await $.fs.read(`${home}/.delegate/latest.json`).catch(() => null)
    if (pointer) {
      try {
        const root = JSON.parse(pointer).root
        if (typeof root === 'string' && root) return root
      } catch {
        // fall through to the session's folder
      }
    }
  }
  return cwd
}

async function poll($: EngineInterface) {
  const root = await findRoot($)
  const text = await $.fs.read(`${root}/.delegate/current.json`).catch(() => null)
  if (!text) return
  let current: Current
  try {
    current = JSON.parse(text)
  } catch {
    return
  }
  let lines: string[] = []
  if (current.log) {
    const path = `${root}/${current.log}`
    const info = await $.fs.stat(path).catch(() => null)
    if (info && info.size > 0) {
      const offset = Math.max(0, info.size - TAIL_BYTES)
      const tail = await $.fs.read(path, { offset, length: info.size - offset }).catch(() => '')
      lines = tail.split('\n').slice(offset > 0 ? 1 : 0).filter(line => line.trim() !== '').slice(-60)
    }
  }
  const next: RunView = {
    runId: current.run_id ?? '',
    step: current.step ?? '?',
    status: current.status ?? 'unknown',
    model: current.model ?? '',
    started: current.started ?? '',
    ended: current.ended ?? null,
    check: checkView(current.check),
    lines,
    parallel: await worktreeRows($, root),
    elapsed: typeof current.elapsed_seconds === 'number' ? current.elapsed_seconds : null,
    usage: current.usage
      ? { turns: current.usage.turns ?? 0, tokens: current.usage.tokens ?? 0, cost: current.usage.cost ?? 0 }
      : null,
  }
  const before = await read($, run)
  if (JSON.stringify(before) !== JSON.stringify(next)) {
    await update($, run, () => next)
  }
  if (next.status === 'running' && (!before || before.runId !== next.runId || before.status !== 'running')) {
    void $.ui.open({ id: PANE, title: TITLE })
    if (!before || before.runId !== next.runId) await update($, written, () => ({}))
  }
  const isDone = ['checked', 'failed', 'timed_out', 'provider_error', 'cancelled'].includes(next.status) ||
    (next.status === 'finished' && before?.status === 'finished')
  // Claimed before any await, so overlapping polls (timer, /delegate, session start) toast a run once;
  // the stored atom keeps it once across reloads.
  if (isDone && lastToast !== next.runId) {
    lastToast = next.runId
    if ((await read($, toasted)) === next.runId) return
    await update($, toasted, () => next.runId)
    const verdict = next.status === 'provider_error'
      ? `provider error (${current.provider_error ?? 'see log'})`
      : next.status === 'timed_out'
      ? `stopped (${current.stopped_because ?? 'watchdog'})`
      : next.status === 'cancelled'
      ? 'cancelled'
      : next.status === 'failed'
      ? 'opencode failed'
      : next.check
        ? (next.check.passed ? 'checks passed' : `checks FAILED (${next.check.problems.length})`) +
          (next.check.diff ? ` · ${next.check.diff}` : '')
        : 'finished'
    $.ui.toast(`Delegate · Step ${next.step}: ${verdict}`)
  }
}


// Nudge: in a project that uses delegate, a large code edit written directly is sent back with the workflow.
// Only files inside the session's project count; scratch files and other folders are never blocked.
async function guard($: EngineInterface, filePath: string, text: string) {
  if (!CODE.test(filePath)) return null
  if (await read($, paused)) return null
  const root = (await $.session.cwd()).replace(/\/+$/, '')
  if (!filePath.startsWith(`${root}/`)) return null
  const inside = filePath.slice(root.length + 1)
  if (/(^|\/)(tests?|__tests__|spec)\//.test(inside) || inside.startsWith('.delegate/')) return null
  const uses = await $.fs.stat(`${root}/.delegate`).catch(() => null)
  if (!uses || uses.kind !== 'dir') return null
  const { limit, totalLimit, testGlobs } = await projectConfig($, root)
  if (testGlobs.some(glob => globToRegExp(glob).test(inside))) return null
  const lineCount = text.split('\n').length
  if (lineCount <= limit) {
    // Many small edits to one file add up: past the total, the change belongs in a step too.
    const soFar = (await read($, written))?.[inside] ?? 0
    if (soFar + lineCount <= totalLimit) {
      await update($, written, counts => ({ ...(counts ?? {}), [inside]: soFar + lineCount }))
      return null
    }
    return `delegate: this project uses the delegate workflow. ${soFar} lines of code were already written directly to ${inside} in this session, and this ` +
      `edit adds ${lineCount}. Small edits that add up to a big change go through a PLAN.md step too: run ` +
      '`delegate run <N>`. The count starts again with the next delegated run; `/delegate pause` turns the guard ' +
      'off for this session (or raise "big_edit_total_lines" in .delegate/config.json).'
  }
  return `delegate: this project uses the delegate workflow and this edit writes ${lineCount} lines of code. ` +
    'Put it in a PLAN.md step with acceptance tests and run `delegate run <N>` so opencode writes it. ' +
    `If this is genuinely a small review fix, keep it under ${limit} lines ` +
    '(or raise "big_edit_lines" in .delegate/config.json).'
}

// The same defaults and glob rules as delegate.py: `**/` is zero or more folders, `*` and `?` never cross `/`.
const DEFAULT_TEST_GLOBS = ['tests/**', 'test/**', '**/__tests__/**', '**/*_test.go', '**/*.spec.*',
  '**/*.test.*', '**/test_*.py']

function globToRegExp(glob: string): RegExp {
  let source = ''
  for (let index = 0; index < glob.length;) {
    if (glob.startsWith('**/', index)) { source += '(?:.*/)?'; index += 3 }
    else if (glob.startsWith('**', index)) { source += '.*'; index += 2 }
    else if (glob[index] === '*') { source += '[^/]*'; index += 1 }
    else if (glob[index] === '?') { source += '[^/]'; index += 1 }
    else { source += (glob[index] ?? '').replace(/[.+^${}()|[\]\\]/g, '\\$&'); index += 1 }
  }
  return new RegExp(`^${source}$`, 's')
}

async function projectConfig($: EngineInterface, root: string): Promise<{ limit: number, totalLimit: number, testGlobs: string[] }> {
  const text = await $.fs.read(`${root}/.delegate/config.json`).catch(() => null)
  let config: { big_edit_lines?: unknown, big_edit_total_lines?: unknown, test_globs?: unknown } = {}
  try {
    config = text ? JSON.parse(text) : {}
  } catch {
    config = {}
  }
  const value = config.big_edit_lines
  const total = config.big_edit_total_lines
  const globs = config.test_globs
  const limit = typeof value === 'number' && value > 0 ? value : BIG_EDIT_LINES
  return {
    limit,
    totalLimit: typeof total === 'number' && total > 0 ? total : 3 * limit,
    testGlobs: Array.isArray(globs) ? globs.filter((g): g is string => typeof g === 'string') : DEFAULT_TEST_GLOBS,
  }
}


export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'delegate',
      description: 'Show the live panel of the latest opencode run; "pause" or "resume" the big-edit guard',
    })
    $.clock.every(POLL_MS, () => poll($))
    void poll($)
    return next(e)
  })

  on('command.run', { command: 'delegate' }, async ($, e) => {
    const word = e.args.trim().toLowerCase()
    if (word === 'pause') {
      await update($, paused, () => true)
      return { text: 'Delegate guard paused for this session: big code edits are allowed until `/delegate resume`.' }
    }
    if (word === 'resume') {
      await update($, paused, () => false)
      return { text: 'Delegate guard is on again: big code edits go through a PLAN.md step.' }
    }
    await poll($)
    await $.ui.open({ id: PANE, title: TITLE })
    const view = await read($, run)
    return { text: view ? `Delegate panel opened: Step ${view.step} is ${view.status}.` : 'Delegate panel opened: no runs yet.' }
  })

  on('prompt.compose', async ($, e, next) => {
    const result = await next(e)
    return { sections: [...result.sections, { id: 'delegate:workflow', text: WORKFLOW, scope: 'session' as const }] }
  })

  on('tool.call', { tool: 'Write' }, async ($, e, next) => {
    const input = e as unknown as { file_path?: string; content?: string }
    const deny = await guard($, input.file_path ?? '', input.content ?? '')
    return deny ? { deny } : next(e)
  })

  on('tool.call', { tool: 'Edit' }, async ($, e, next) => {
    const input = e as unknown as { file_path?: string; new_string?: string }
    const deny = await guard($, input.file_path ?? '', input.new_string ?? '')
    return deny ? { deny } : next(e)
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text } = $.ui.resolve(e)
    const view = await read($, run)
    if (!view) {
      return (
        <Box flexDirection="column">
          <Text dimColor>No delegated run yet.</Text>
          <Text dimColor>Claude starts one with `delegate run N`; it shows here live.</Text>
        </Box>
      )
    }
    const room = Math.max(4, (e.viewport?.rows ?? 30) - 8)
    const color = view.status === 'running' ? 'yellow'
      : ['failed', 'timed_out', 'provider_error', 'cancelled'].includes(view.status) || view.check?.passed === false ? 'red' : 'green'
    return (
      <Box flexDirection="column">
        <Text bold color={color}>Step {view.step} · {view.status}{headerNumbers(view, Date.now())}</Text>
        <Text dimColor>{view.model} · started {view.started.replace('T', ' ').slice(0, 19)}{view.ended ? ` · ended ${view.ended.replace('T', ' ').slice(11, 19)}` : ''}</Text>
        {view.check && (
          <Box flexDirection="column">
            <Text color={view.check.passed ? 'green' : 'red'}>Checks: {view.check.passed ? 'PASS' : 'FAIL'} · {view.check.suite}</Text>
            {view.check.problems.map(problem => <Text color="red">  {problem}</Text>)}
            {view.check.diff && (
              <Text dimColor wrap="truncate-end">  {view.check.diff}: {view.check.files.slice(0, 6).join(', ')}{view.check.files.length > 6 ? ` +${view.check.files.length - 6} more` : ''}</Text>
            )}
          </Box>
        )}
        {(view.parallel ?? []).map(row => (
          <Text color="yellow" wrap="truncate-end">⇉ Step {row.step} · {row.status} in a worktree · {row.model}</Text>
        ))}
        <Text dimColor>────────────────────────</Text>
        {view.lines.slice(-room).map(line => <Text wrap="truncate-end">{line}</Text>)}
      </Box>
    )
  })
}
