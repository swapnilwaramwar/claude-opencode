import { expect, test } from 'claude-code/testing'

// Each `on` hook below stands for the engine: a session in ROOT, a tiny file system, a HOME of /home/me.
const ROOT = '/work/project'
const HOME = '/home/me'
const BIG = Array.from({ length: 80 }, (_, index) => `line ${index}`).join('\n')

type Files = Record<string, string>

type Listing = Record<string, { name: string; kind: 'file' | 'dir' | 'other' }[]>

function engine(on: any, files: Files, dirs: string[] = [], lists: Listing = {}) {
  on('session.cwd', () => ({ value: ROOT }))
  on('fs.list', (_: unknown, e: { path: string }) => {
    if (e.path in lists) return { value: lists[e.path] }
    throw new Error(`ENOENT: ${e.path}`)
  })
  on('fs.stat', (_: unknown, e: { path: string }) => {
    if (dirs.includes(e.path)) return { value: { kind: 'dir' } }
    if (e.path in files) return { value: { kind: 'file', size: (files[e.path] ?? '').length } }
    throw new Error(`ENOENT: ${e.path}`)
  })
  on('fs.read', (_: unknown, e: { path: string }) => {
    if (e.path in files) return { value: files[e.path] }
    throw new Error(`ENOENT: ${e.path}`)
  })
  on('process.run', () => ({ value: { exitCode: 0, stdout: `${HOME}\n`, stderr: '' } }))
  on('tool.call', () => ({ result: {} }))
  on('command.register', () => ({ value: { command: 'delegate' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('clock.every', () => ({ value: undefined }))
  on('session.start', (_: unknown, e: { cwd: string }) => ({ cwd: e.cwd }))
}

function denied(result: unknown): boolean {
  return JSON.stringify(result ?? {}).includes('delegate workflow')
}

const DELEGATE_PROJECT = [`${ROOT}/.delegate`]

test('a big code write inside a delegate project is sent back', async ($, on) => {
  engine(on, {}, DELEGATE_PROJECT)
  const result = await $.tool.call({ tool: 'Write', file_path: `${ROOT}/src/app.py`, content: BIG } as never)
  expect(denied(result)).toBe(true)
})

test('a big Edit inside a delegate project is sent back too', async ($, on) => {
  engine(on, {}, DELEGATE_PROJECT)
  const result = await $.tool.call({
    tool: 'Edit', file_path: `${ROOT}/src/app.py`, old_string: 'x', new_string: BIG,
  } as never)
  expect(denied(result)).toBe(true)
})

test('tests, small edits and non-code files pass', async ($, on) => {
  engine(on, {}, DELEGATE_PROJECT)
  for (const path of [`${ROOT}/tests/test_app.py`, `${ROOT}/web/__tests__/app.test.ts`, `${ROOT}/PLAN.md`]) {
    const result = await $.tool.call({ tool: 'Write', file_path: path, content: BIG } as never)
    expect(denied(result)).toBe(false)
  }
  const small = await $.tool.call({ tool: 'Write', file_path: `${ROOT}/src/app.py`, content: 'x = 1\n' } as never)
  expect(denied(small)).toBe(false)
})

test('files outside the session project are never blocked', async ($, on) => {
  engine(on, {}, DELEGATE_PROJECT)
  for (const path of ['/tmp/scratch/reference.py', '/work/project-other/app.py']) {
    const result = await $.tool.call({ tool: 'Write', file_path: path, content: BIG } as never)
    expect(denied(result)).toBe(false)
  }
})

test('a project without .delegate is not guarded', async ($, on) => {
  engine(on, {})
  const result = await $.tool.call({ tool: 'Write', file_path: `${ROOT}/src/app.py`, content: BIG } as never)
  expect(denied(result)).toBe(false)
})

test('big_edit_lines in the config raises the limit', async ($, on) => {
  engine(on, { [`${ROOT}/.delegate/config.json`]: JSON.stringify({ big_edit_lines: 100 }) }, DELEGATE_PROJECT)
  const result = await $.tool.call({ tool: 'Write', file_path: `${ROOT}/src/app.py`, content: BIG } as never)
  expect(denied(result)).toBe(false)
})

const PANE = {
  plugin: 'delegate',
  component: 'Pane',
  requestId: 'delegate',
  props: {
    title: 'Delegate · opencode',
    isFocused: false,
    bodyColumns: 80,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 30 },
    view: {},
  },
} as const

function run(step: string, status: string, extra: object = {}) {
  return JSON.stringify({
    step, run_id: `${step}-1`, status, model: 'free-model', started: '2026-12-04T17:00:00',
    ended: null, log: null, check: null, ...extra,
  })
}

test('the panel follows the session project before the global pointer', async ($, on) => {
  engine(on, {
    [`${ROOT}/.delegate/current.json`]: run('7', 'running'),
    [`${HOME}/.delegate/latest.json`]: JSON.stringify({ root: '/work/elsewhere' }),
    ['/work/elsewhere/.delegate/current.json']: run('2', 'running'),
  }, DELEGATE_PROJECT)
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface } as never)
    expect((await ui.find({ type: 'Text', text: /^Step/ }))?.text).toMatch(/^Step 7 · running( · \d+h \d+m)?$/)
    await ui.unmount()
  }
})

test('the panel follows a run in another project when the session has none', async ($, on) => {
  engine(on, {
    [`${HOME}/.delegate/latest.json`]: JSON.stringify({ root: '/work/elsewhere' }),
    ['/work/elsewhere/.delegate/current.json']: run('2', 'running'),
  })
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' } as never)
  expect((await ui.find({ type: 'Text', text: /^Step/ }))?.text).toMatch(/^Step 2 · running( · \d+h \d+m)?$/)
  await ui.unmount()
})

test('a run the watchdog stopped gets one toast that says why', async ($, on) => {
  const toasts: string[] = []
  on('ui.toast', (_: unknown, e: unknown) => {
    toasts.push(JSON.stringify(e))
    return { value: undefined }
  })
  engine(on, { [`${ROOT}/.delegate/current.json`]: run('4', 'timed_out', { stopped_because: 'idle' }) }, DELEGATE_PROJECT)
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  expect(toasts.length).toBe(1)
  expect(toasts[0]).toContain('Step 4: stopped (idle)')
})

test('a run stopped by a provider error gets one toast naming the error', async ($, on) => {
  const toasts: string[] = []
  on('ui.toast', (_: unknown, e: unknown) => {
    toasts.push(JSON.stringify(e))
    return { value: undefined }
  })
  engine(on, {
    [`${ROOT}/.delegate/current.json`]: run('9', 'provider_error', {
      stopped_because: 'provider_error', provider_error: 'Free usage limit reached',
    }),
  }, DELEGATE_PROJECT)
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  expect(toasts.length).toBe(1)
  expect(toasts[0]).toContain('Step 9: provider error (Free usage limit reached)')
})

test('a cancelled run gets one toast that says so', async ($, on) => {
  const toasts: string[] = []
  on('ui.toast', (_: unknown, e: unknown) => {
    toasts.push(JSON.stringify(e))
    return { value: undefined }
  })
  engine(on, { [`${ROOT}/.delegate/current.json`]: run('12', 'cancelled', { stopped_because: 'cancelled' }) }, DELEGATE_PROJECT)
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  expect(toasts.length).toBe(1)
  expect(toasts[0]).toContain('Step 12: cancelled')
})

test('test files anywhere (the default test_globs) pass the guard', async ($, on) => {
  engine(on, {}, DELEGATE_PROJECT)
  for (const path of [`${ROOT}/pkg/math_test.go`, `${ROOT}/web/button.spec.ts`, `${ROOT}/src/test_util.py`]) {
    const result = await $.tool.call({ tool: 'Write', file_path: path, content: BIG } as never)
    expect(denied(result)).toBe(false)
  }
  const code = await $.tool.call({ tool: 'Write', file_path: `${ROOT}/src/contest.py`, content: BIG } as never)
  expect(denied(code)).toBe(true)
})

test('test_globs from the config are honoured', async ($, on) => {
  engine(on, { [`${ROOT}/.delegate/config.json`]: JSON.stringify({ test_globs: ['checks/**'] }) }, DELEGATE_PROJECT)
  const check = await $.tool.call({ tool: 'Write', file_path: `${ROOT}/checks/deep/a.py`, content: BIG } as never)
  expect(denied(check)).toBe(false)
  const go = await $.tool.call({ tool: 'Write', file_path: `${ROOT}/pkg/math_test.go`, content: BIG } as never)
  expect(denied(go)).toBe(true)
})

test('a checked run toasts its diff stat', async ($, on) => {
  const toasts: string[] = []
  on('ui.toast', (_: unknown, e: unknown) => {
    toasts.push(JSON.stringify(e))
    return { value: undefined }
  })
  engine(on, {
    [`${ROOT}/.delegate/current.json`]: run('13', 'checked', {
      check: { passed: true, suite: { passed: true, ran: 3, summary: 'OK' },
        diff_stat: { 'app.py': [3, 1], 'lib/util.py': [2, 0] } },
    }),
  }, DELEGATE_PROJECT)
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  expect(toasts.length).toBe(1)
  expect(toasts[0]).toContain('Step 13: checks passed · +5 -1 in 2 files')
})

test('/delegate pause lets big edits through in this session, /delegate resume stops them again', async ($, on) => {
  engine(on, {}, DELEGATE_PROJECT)
  const write = () => $.tool.call({ tool: 'Write', file_path: `${ROOT}/src/schema.py`, content: BIG } as never)
  expect(denied(await write())).toBe(true)
  const paused = await $.command.run({ command: 'delegate', args: 'pause' } as never)
  expect(JSON.stringify(paused)).toContain('paused for this session')
  expect(denied(await write())).toBe(false)
  await $.command.run({ command: 'delegate', args: ' Resume ' } as never)
  expect(denied(await write())).toBe(true)
})

test('steps running in worktrees get a row each', async ($, on) => {
  on('ui.toast', () => ({ value: undefined }))
  const worktrees = `${ROOT}/.delegate/worktrees`
  engine(on, {
    [`${ROOT}/.delegate/current.json`]: run('5', 'checked'),
    [`${worktrees}/1-a/.delegate/current.json`]: run('1', 'running'),
    [`${worktrees}/2-b/.delegate/current.json`]: run('2', 'checked'),
  }, DELEGATE_PROJECT, { [worktrees]: [{ name: '1-a', kind: 'dir' }, { name: '2-b', kind: 'dir' }, { name: 'x', kind: 'file' }] })
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  const ui = await $.ui.mount({ plugin: 'delegate', component: 'Pane', requestId: 'delegate', surface: 'desktop', props: {} } as never)
  expect((await ui.find({ type: 'Text', text: /^Step 5/ }))?.text).toBe('Step 5 · checked')
  expect((await ui.find({ type: 'Text', text: /worktree/ }))?.text).toBe('⇉ Step 1 · running in a worktree · free-model')
  expect(await ui.find({ type: 'Text', text: /Step 2/ })).toBeFalsy()
  await ui.unmount()
})

test('the header shows the time, tokens and cost of a finished run', async ($, on) => {
  on('ui.toast', () => ({ value: undefined }))
  engine(on, {
    [`${ROOT}/.delegate/current.json`]: run('19', 'checked', {
      elapsed_seconds: 83.4, usage: { sessions: 1, turns: 12, tokens: 14321, input: 14000, output: 321, cost: 0 },
    }),
  }, DELEGATE_PROJECT)
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  const ui = await $.ui.mount({ plugin: 'delegate', component: 'Pane', requestId: 'delegate', surface: 'desktop', props: {} } as never)
  expect((await ui.find({ type: 'Text', text: /^Step 19/ }))?.text).toBe('Step 19 · checked · 1m 23s · 14k tok · $0.00')
  await ui.unmount()
})

test('a run without usage shows only its time', async ($, on) => {
  on('ui.toast', () => ({ value: undefined }))
  engine(on, { [`${ROOT}/.delegate/current.json`]: run('7', 'checked', { elapsed_seconds: 9.6 }) }, DELEGATE_PROJECT)
  await $.session.start({ cwd: ROOT, surface: 'desktop', isInteractive: true } as never)
  await $.command.run({ command: 'delegate', args: '' } as never)
  const ui = await $.ui.mount({ plugin: 'delegate', component: 'Pane', requestId: 'delegate', surface: 'desktop', props: {} } as never)
  expect((await ui.find({ type: 'Text', text: /^Step 7/ }))?.text).toBe('Step 7 · checked · 10s')
  await ui.unmount()
})

const SMALL = Array.from({ length: 50 }, (_, index) => `line ${index}`).join('\n')

test('small edits to one file that add up past the total are sent back', async ($, on) => {
  engine(on, {}, DELEGATE_PROJECT)
  const edit = (path: string) => $.tool.call({ tool: 'Edit', file_path: path, old_string: 'x', new_string: SMALL } as never)
  for (let round = 0; round < 3; round++) expect(denied(await edit(`${ROOT}/src/app.py`))).toBe(false)
  expect(denied(await edit(`${ROOT}/src/app.py`))).toBe(true)
  expect(denied(await edit(`${ROOT}/src/other.py`))).toBe(false)
})

test('big_edit_total_lines sets the total, and pause turns the count off', async ($, on) => {
  engine(on, { [`${ROOT}/.delegate/config.json`]: JSON.stringify({ big_edit_total_lines: 60 }) }, DELEGATE_PROJECT)
  const edit = () => $.tool.call({ tool: 'Edit', file_path: `${ROOT}/src/app.py`, old_string: 'x', new_string: SMALL } as never)
  expect(denied(await edit())).toBe(false)
  expect(denied(await edit())).toBe(true)
  await $.command.run({ command: 'delegate', args: 'pause' } as never)
  expect(denied(await edit())).toBe(false)
})

