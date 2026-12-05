# claude-opencode

**Claude plans. A free model writes the code. A referee makes sure it didn't cheat.**

[![tests](https://github.com/swapnilwaramwar/claude-opencode/actions/workflows/tests.yml/badge.svg)](https://github.com/swapnilwaramwar/claude-opencode/actions/workflows/tests.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

![A real run in the Claude desktop app: the live panel follows the worker, a toast says the checks passed, and delegate diff shows the change](docs/demo.gif)

*A real run: a free model adds `slugify()`, the panel follows it live, the toast reports the check, and `delegate diff` shows what changed.*

## Why

Tokens from a frontier model like Claude are expensive. Most of them go into typing code, not into thinking.
Cheap and free models type code well, but they cut corners: they edit the tests until they pass, touch files they
were not asked to touch, skip the report, or hang and never come back.

claude-opencode splits the work. Claude keeps the thinking: the plan, the acceptance tests and the review.
[opencode](https://opencode.ai) with a free model does the typing. Then a program checks the result. It does not
trust what the worker says it did.

## How it works

The worker gets only its step's text and the files it may edit, not the whole plan.

```
 Claude                          delegate (the referee)                 opencode + free model
 ──────                          ──────────────────────                 ─────────────────────
 writes "## Step N" in PLAN.md
 writes failing tests in tests/
 runs `delegate run N`  ───────▶ snapshot: hashes of tests and files
                                 starts the worker, streams its log ──▶ edits the allowed files
                                 watchdog: stops it if it hangs        runs the tests
                                                                ◀────  appends a report to PLAN.md
                                 checks: tests unchanged? only allowed
                                 files? suite passes? report? headings?
                                 writes diff.patch
 reads the check summary  ◀───── Step N check: PASS / FAIL
 reviews `delegate diff N`
```

## What the referee checks

| Check | What it catches |
|---|---|
| Tests unchanged | The sha256 of every test file (`test_globs`; default `tests/**`, `test/**`, `**/__tests__/**`, `**/*_test.go`, `**/*.spec.*`, `**/*.test.*`, `**/test_*.py`) is compared before and after. Editing, adding or deleting a test fails the step. |
| Only allowed files changed | Every changed file must be on the step's `**Files you may edit:**` line. It uses `git ls-files`, and walks the folder when there is no git repository. |
| Full suite passes | Your test command must exit 0. |
| Report written | The worker must add `### Step N` under `## Progress log` in `PLAN.md`. |
| No headings deleted | Every heading of `PLAN.md` from before the run must still be there. |
| Provider errors | opencode only logs a quota, balance, key or rate-limit error (or OpenRouter's "0 endpoints" refusal) and may then wait forever. The referee reads its error log, stops the worker at once and starts the next model in `fallback_models` (default: `opencode/nemotron-3.5-super-vl-free`), but only when the failed worker changed nothing. |
| Watchdog | The worker is stopped when it prints nothing for `idle_seconds` (default 600) or runs longer than `timeout_seconds` (default 1800). The run is still checked. |
| `diff.patch` | Exactly what the worker changed, measured from the files as they were before the run, not from the last commit. Your own uncommitted edits stay out of it. |

## The live panel

The Claude Code mod in `mod/` adds a "Delegate · opencode" panel. It follows the run live: the step, the status,
the model, the start and end times, the check verdict with the diff stat (`+12 -3 in 2 files` and the file names),
and the last lines of the worker's log. Steps running in their own worktree (`--worktree`) get one row each. When a
run ends you get one toast, for example `Delegate · Step 3: checks passed · +12 -3 in 2 files`. `/delegate` opens
the panel.

![The Delegate panel header after a passing run](docs/panel.png)

The mod also adds the workflow to Claude's system prompt, and an edit-size guard. In a project that has a
`.delegate/` folder, when Claude tries to write more than 60 lines of code in one edit, the guard sends the edit
back with the workflow. Test files (the project's `test_globs`), `PLAN.md`, other documents and files outside the
project are never blocked. Set `"big_edit_lines"` in `.delegate/config.json` to change the limit. Small edits add
up: once the code written directly to one file in this session passes `"big_edit_total_lines"` (default three times
`big_edit_lines`), the guard sends the next edit back too; the count starts again with each delegated run. For generated
files, migrations or schemas, `/delegate pause` turns the guard off for this session only, and `/delegate resume`
turns it back on.

## Quick start

1. Install [opencode](https://opencode.ai) and check that `opencode run "hello"` answers. For more free models
   with their own quota, connect OpenRouter too (`opencode auth login`, see
   [Free models on OpenRouter](#free-models-on-openrouter)).
2. Get claude-opencode and put `delegate` on your `PATH`:

   ```sh
   git clone https://github.com/swapnilwaramwar/claude-opencode
   ln -s "$PWD/claude-opencode/delegate.py" ~/.local/bin/delegate
   delegate --version
   ```

3. Set up a project. This creates `AGENTS.md`, `PLAN.md`, `.delegate/config.json` and opencode's global rules
   file, and never overwrites a file that exists:

   ```sh
   cd ~/projects/my-app
   delegate init
   ```

4. Install the Claude Code mod (in a terminal; or the same with `/plugin` inside Claude Code):

   ```sh
   claude plugin marketplace add swapnilwaramwar/claude-opencode
   claude plugin install delegate@claude-opencode
   ```

5. Ask Claude for a feature. With the mod, Claude writes the step and its tests, starts `delegate run N`, and
   reviews the result. Without the mod, you run the same commands yourself.

You need Python 3.10 or newer. There are no other dependencies.

## Commands

Every command takes `--root DIR` (default: the current folder).

| Command | What it does |
|---|---|
| `delegate init [--no-global]` | Creates `AGENTS.md`, `PLAN.md`, `.delegate/config.json`, a `.delegate/` line in `.gitignore`, and opencode's global rules (`$XDG_CONFIG_HOME/opencode/AGENTS.md` or `~/.config/opencode/AGENTS.md`). Only where missing. `--no-global` skips the global rules. |
| `delegate run N [--model M] [--no-check] [--timeout S] [--idle S] [--no-fallback] [--retries N]` | Snapshots the project, runs opencode on Step N, streams the log, then checks. On a provider error it moves to the next fallback model; `--no-fallback` turns that off. With `--retries N`, a check that failed only on the suite or the report goes back to the worker up to N times. Returns 0 only when the worker exits 0, the watchdog did not stop it, and the check passes. Refuses (returns 2) when `PLAN.md` has no `## Step N:` or another run is going. |
| `delegate check N` | Checks the latest run of Step N again. First line: `Step N check: PASS` or `FAIL`. Returns 0 on PASS, 1 on FAIL, 2 when there is no run. |
| `delegate diff N` | Prints the `diff.patch` of the latest run of Step N. |
| `delegate status [--json]` | Shows the latest run: step, status, model, times, why it stopped, check result. |
| `delegate status --all` | One line per step in `.delegate/runs/`: runs, last check result, total turns, tokens and cost. |
| `delegate cancel [--no-check]` | Stops the running worker (no fallback model, no retry), checks the run unless `--no-check`, sets the status to `cancelled` and waits up to 20 s for the run to end. Returns 0 when stopped, 1 if it did not stop in 20 s, 2 when no run is in progress. |
| `delegate revert N [--root R]` | Undoes the worker's edits from the latest run of Step N (the files in its `check.json`): puts back each file from the run's `before/` copy, or from `git HEAD` if it was clean, and deletes files the worker added (and folders left empty). Files over 1 MB with no copy are skipped. Never touches `PLAN.md`, `tests/` or `.delegate/`. Refuses during a run (returns 2); needs `delegate check N` first. |
| `delegate --version` | Prints the version. |

```sh
delegate run 4
delegate run 4 --model opencode/deepseek-v4.1-flash-free --idle 300
delegate check 4
delegate diff 4
delegate status --json
```

## Free models on OpenRouter

opencode's own free models share one account quota: when "Free usage limit reached" appears, every one of them
stops. OpenRouter's free models have a quota of their own, so they make good main or fallback models.

1. Connect OpenRouter in opencode: `opencode auth login`, pick OpenRouter, paste your key.
2. OpenRouter's free endpoints may train on your prompts. Allow that at https://openrouter.ai/settings/privacy
   ("Allow free endpoints that train on request data"), or every request fails with "0 endpoints out of 1
   requested are available". Your prompts include your code, so think about private projects first.
3. Put the models in `.delegate/config.json`:

```json
{
  "model": "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
  "fallback_models": [
    "openrouter/nvidia/nemotron-3.5-super-vl:free",
    "openrouter/nvidia/nemotron-3.5-lightning:free",
    "openrouter/baidu/ernie-5.5-flash-preview:free"
  ]
}
```

One small step (write a function and a script, pass 2 tests), all models at the same time, December 2026:

| Model (OpenRouter, free) | Time | Result |
|---|---|---|
| `nvidia/nemotron-3.5-super-vl:free` | 17 s | PASS |
| `nvidia/nemotron-3.5-lightning:free` | 22 s | PASS |
| `baidu/ernie-5.5-flash-preview:free` | 26 s | PASS |
| `google/gemma-4-31b-it:free` | 72 s | failed: rate-limited upstream |
| `google/gemma-4-26b-a4b-it:free` | 72 s | failed: rate-limited upstream |

`nvidia/nemotron-3-ultra-550b-a55b:free` is the largest and slower to answer, but it handles bigger steps well.
Free endpoints change speed with load, so treat these numbers as a snapshot, and mix vendors in the chain so one
busy provider does not stop a run.

## Writing a step

A step is a section of `PLAN.md`. The worker does one step per run.

```markdown
## Step 4: a watchdog for the worker

**Files you may edit:** `delegate.py`

**Change:** start opencode with stdin=DEVNULL. Stop it when it prints nothing for `idle` seconds ...

**Done when:** `python3 -m unittest tests.test_watchdog -v` passes, and the full suite passes.
```

Write the tests first, and check that they fail. The step's `**Files you may edit:**` line is what the referee
enforces: put every file the worker may touch on it, in backticks.
An entry with `*` or `?` is a pattern: `src/api/*.ts` allows every `.ts` file directly in `src/api/` (`*` never
crosses a folder), and `lib/**` allows everything under `lib/`. Only exact paths are attached to the prompt.

## Settings

`.delegate/config.json`:

```json
{
  "model": "opencode/deepseek-v4.1-flash-free",
  "test_command": ["python3", "-m", "unittest", "discover", "-s", "tests"],
  "timeout_seconds": 1800,
  "idle_seconds": 600,
  "fallback_models": ["opencode/nemotron-3.5-super-vl-free"],
  "retries": 0,
  "usage": true,
  "test_globs": ["tests/**", "test/**", "**/__tests__/**", "**/*_test.go", "**/*.spec.*", "**/*.test.*", "**/test_*.py"],
  "big_edit_lines": 60
}
```

- `model`: the `--model` flag wins, then `DELEGATE_MODEL`, then this file, then the built-in default.
- `test_command`: the command that runs your full suite. `delegate init` picks it: `pyproject.toml` mentioning pytest, then a real `npm test` script, then `go.mod`, then `Cargo.toml`, else unittest.
- `timeout_seconds` and `idle_seconds`: the watchdog limits. The `--timeout` and `--idle` flags win.
- `fallback_models`: models to try, in order, when the provider refuses the current one. `[]` turns fallback off.
  Note: an account-wide limit (opencode's free usage limit) blocks every free model at once.
- `retries`: how many times a failed check may go back to the worker (see Auto-retry). The `--retries` flag wins.
- `usage`: `true` records the turns, tokens and cost of each run from `opencode export` (two more opencode calls,
  made while the check runs). `delegate init` turns it on; an older `config.json` without the key keeps it off.
- `test_globs`: which files count as tests (protected like `tests/`). `**/` matches any number of folders, `*` and `?` never cross a `/`.
  The default fits Python, Go and JavaScript layouts; set your own list to override it.
- `big_edit_lines`: the edit-size guard of the mod.

Environment variables:

- `DELEGATE_MODEL`: the model when `--model` is not given.
- `DELEGATE_OPENCODE`: the opencode program. Without it, `opencode` on your `PATH`, then `~/.opencode/bin/opencode`.
- `DELEGATE_HOME`: where `delegate run` writes `latest.json`, a pointer to the latest run in any project (default
  `~/.delegate`). The panel prefers the session's own project and follows this pointer when that has no run.

`delegate run` starts opencode with `PWD` set to the project root, with no input (stdin), and in its own process
group, so the watchdog can stop it and every process it started.

## Auto-retry

With `retries` above 0, a failed check goes back to the worker, in the same opencode session, but only when the
suite failed or the report is missing, and nothing else. The retry prompt holds the failed checks and the last 40
lines of the test output, not the plan. A changed test, a file outside the step's list, a removed heading, a
watchdog stop or a provider error never retries: those are for Claude to review. Each retry k gets its own
`runs/<run_id>/attempt-<k>/` folder (`opencode.log`, `before.json`, `before/`, `check.json`), and `current.json`
lists every attempt. The run's own `check.json` and `diff.patch` always cover the whole run. A passing run pays
nothing for this.

## Other workers

The referee does not trust the worker, so any command-line agent can be the worker. Set `"runner"` in
`.delegate/config.json`. Without it, or with `"opencode"`, nothing changes.

| `runner` | Command that starts the worker |
|---|---|
| `"codex"` | `codex exec -m {model} --sandbox workspace-write {prompt}` |
| `"gemini"` | `gemini -m {model} --approval-mode auto_edit -p {prompt}` |

`codex` and `gemini` must be installed and signed in by you. `delegate` never does that for you.
Also set `"model"` (and `"fallback_models"`, or `[]`) to model names that worker knows: the defaults are opencode
model names. With `gemini`, the `auto_edit` mode lets it edit files but not run commands; the referee still runs
your suite after it.

A custom worker is a list of strings. `{model}`, `{title}` (`Step 3`) and `{prompt}` are replaced in every
element, and `{prompt}` must appear at least once:

```json
{"runner": ["my-agent", "run", "--model={model}", "--name", "{title}", "{prompt}"]}
```

A custom or preset worker gets no `--file`, no `--print-logs` and no `--session` (those are opencode features),
and a retry starts the command again with the retry prompt. The referee still checks everything: the files the
step may edit, the tests, the suite and the report. The watchdog, the fallback models, retries and `cancel` work
as before. `current.json` records the runner as `opencode`, the preset name or `custom`. A bad `runner` makes
`delegate run` print `Bad "runner" in .delegate/config.json: ...` and exit 2 before anything starts.

## The `.delegate/` folder

```
.delegate/
  config.json          settings
  current.json         the latest run
  runs/
    <run_id>/
      before.json      snapshot taken before the run
      before/          copies of the files that were already changed before the run (up to 1 MB each)
      opencode.log     the live log, ANSI codes removed
      check.json       the check verdict
      diff.patch       what the worker changed
      usage.json       turns, tokens and cost of the run (null for a non-opencode worker)
```

`current.json` also has `elapsed_seconds` (first worker start to end of the last worker attempt, rounded to 0.1)
and `usage` (`sessions`, `turns`, `tokens`, `input`, `output`, `cost`; `null` when none is known). Only the
`opencode` runner collects usage, only with `"usage": true`, and in the background while the check runs.

`run_id` is `STEP-<UTC time as %Y%m%dT%H%M%S%f>`, for example `2-20261204T120000123456`. If that folder already
exists, `-2`, then `-3`, and so on is added, so no two runs share one folder.

## Parallel steps

`delegate run N --worktree` runs a step in its own git worktree, so independent steps can run at the same time
(start one `delegate run` per step). Use it only for steps that touch different files. It needs a git repository;
otherwise it prints `--worktree needs a git repository` and returns 2.

- **Start:** the worktree is `.delegate/worktrees/<step>-<UTC stamp>` (detached at `HEAD`). Claude's uncommitted
  state is copied in first: every changed or new file, deleted files are removed, and `.delegate/config.json`.
- **Run:** the normal run happens inside the worktree. The main tree's `current.json` is not written, so
  worktree runs never block each other or a normal run.
- **Merge:** only when the check passed, under a lock (`.delegate/merge.lock`). For the changed files plus
  `PLAN.md`, the result is the worktree's file if the main tree did not change it, the main tree's file if the
  worktree did not change it, and otherwise a three-way text merge (`git merge-file`). `PLAN.md` is merged with
  `--union`, so reports from steps that finish together are all kept. The run folder is copied to the main tree
  and the worktree is removed.
- **Conflict:** a delete against an edit, binary content or overlapping edits. Nothing is changed in the main
  tree, the worktree is kept, and `delegate` prints `not merged: conflict in <paths>; the worktree is kept: <wt>`
  and returns 1.
- **Failed check:** the worktree is kept and `delegate` prints
  `not merged: the check did not pass; the worktree is kept: <wt>`.
- **A kept worktree** is a normal git worktree: look at it, fix it, or drop it with
  `git worktree remove --force <wt>`.

## Speed

The referee adds no waiting to a normal run:

- The watchdog only acts on a worker that is stuck. When the worker exits, `delegate` goes straight to the check.
- The snapshot uses `git ls-files`, which lists only changed and untracked files. Without git it walks the folder
  and skips `.git`, `node_modules`, `.venv`, `venv` and `__pycache__`.
- The diff only copies the files that were already changed before the run.

The test suite of this repository runs in about 15 seconds.

## Troubleshooting

**The run stopped: provider error.** Every model in the chain was refused, for example with
`Free usage limit reached` (opencode's free quota is per account, so all free models stop together) or
`Your balance is empty`. Wait for the quota to reset, add credit, or add a model from another provider to
`fallback_models`. `delegate status` shows the models tried and the error.

**OpenRouter: "0 endpoints out of 1 requested are available".** OpenRouter's free endpoints may train on
your prompts, and your account's privacy settings forbid that. Allow it at https://openrouter.ai/settings/privacy
(your prompts, which include your code, may then be stored and used for training), or use a paid endpoint. A
working OpenRouter free model is a good `fallback_models` entry: it has its own quota, apart from opencode's.

**The run stopped: idle.** The worker printed nothing for `idle_seconds`. Run the same model by hand with
`opencode run --print-logs -m <model> "hello"` to see what it waits for. If the worker is just slow, raise
`idle_seconds` or pass `--idle`.

**"Invalid credential"**: a stored key with spaces in it breaks even free models. Remove the key or fix the
spaces, then try again.

**"Your balance is empty"**: use a free model, or add credit to your account.

**The panel shows another project's run.** The panel follows the session's own project when it has a
`.delegate/current.json`, and otherwise the latest run on the computer (`~/.delegate/latest.json`).

## Status and roadmap

This is v0.5.0. Since v0.2: auto-retry, scoped handoff, `delegate cancel` and `delegate revert` (v0.3); tests in
any folder, globs in the allowed list, other test runners, other workers and parallel steps in worktrees (v0.4);
time, turns, tokens and cost of every run, the diff stat and `/delegate pause` (v0.5). What is still open is in
[FEATURES_PLAN.md](FEATURES_PLAN.md), under one rule: nothing may slow down the normal path.
claude-opencode was built with itself: `PLAN.md` holds every step, and the Progress log holds every worker report and
review.

## Contributing

Issues and pull requests are welcome. Before you send one, run both test suites:

```sh
python3 -m unittest discover -s tests
claude plugin test mod
```

`python3 tests/parallel.py` runs the same Python tests with one process per module, about three times faster.
The tests never call the real opencode: they point `DELEGATE_OPENCODE` at a fake script. See
[CONTRIBUTING.md](CONTRIBUTING.md) for how a change is made.

## License

MIT, see [LICENSE](LICENSE).
