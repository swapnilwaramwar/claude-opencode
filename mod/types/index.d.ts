export type CheckView = {
  passed: boolean
  problems: string[]
  suite: string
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
}

declare module 'claude-code' {
  interface PluginState {
    delegate: {
      run: Shaped<RunView | null>
      toasted: Shaped<string | null>
    }
  }
}
