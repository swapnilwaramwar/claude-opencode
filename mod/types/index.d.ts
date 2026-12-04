export type CheckView = {
  passed: boolean
  problems: string[]
  suite: string
  diff: string | null
  files: string[]
}

export type ParallelRow = {
  step: string
  status: string
  model: string
}

export type RunView = {
  runId: string
  step: string
  status: string
  model: string
  started: string
  ended: string | null
  check: CheckView | null
  lines: string[]
  parallel: ParallelRow[]
  elapsed: number | null
  usage: { turns: number; tokens: number; cost: number } | null
}

declare module 'claude-code' {
  interface PluginState {
    delegate: {
      run: Shaped<RunView | null>
      toasted: Shaped<string | null>
      paused: Shaped<boolean>
      written: Shaped<Record<string, number>>
    }
  }
}
