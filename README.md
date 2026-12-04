# claude-leash

**Claude plans. A free model writes the code. A referee makes sure it didn't cheat.**

[![tests](https://github.com/swapnilwaramwar/claude-leash/actions/workflows/tests.yml/badge.svg)](https://github.com/swapnilwaramwar/claude-leash/actions/workflows/tests.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

## Why

Tokens from a frontier model like Claude are expensive. Most of them go into typing code, not into thinking.
Cheap and free models type code well, but they cut corners: they edit the tests until they pass, touch files they
were not asked to touch, skip the report, or hang and never come back.

claude-leash splits the work. Claude keeps the thinking: the plan, the acceptance tests and the review.
[opencode](https://opencode.ai) with a free model does the typing. Then a program checks the result. It does not
trust what the worker says it did.

## How it works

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
| Tests unchanged | The sha256 of every file in `tests/` is compared before and after. Editing, adding or deleting a test fails the step. |
| Only allowed files changed | Every changed file must be on the step's `**Files you may edit:**` line. It uses `git ls-files`, and walks the folder when there is no git repository. |
| Full suite passes | Your test command must exit 0. |
| Report written | The worker must add `### Step N` under `## Progress log` in `PLAN.md`. |
| No headings deleted | Every heading of `PLAN.md` from before the run must still be there. |
| Watchdog | The worker is stopped when it prints nothing for `idle_seconds` (default 600) or runs longer than `timeout_seconds` (default 1800). The run is still checked. |
| `diff.patch` | Exactly what the worker changed, measured from the files as they were before the run, not from the last commit. Your own uncommitted edits stay out of it. |

## The live panel

The Claude Code mod in `mod/` adds a "Delegate · opencode" panel. It follows the run live: the step, the status,
the model, the start and end times, the check verdict, and the last lines of the worker's log. When a run ends you
get one toast, for example `Delegate · Step 3: checks passed`. `/delegate` opens the panel.

![The Delegate panel header after a passing run](docs/panel.png)

The mod also adds the workflow to Claude's system prompt, and an edit-size guard. In a project that has a
`.delegate/` folder, when Claude tries to write more than 60 lines of code in one edit, the guard sends the edit
back with the workflow. Tests, `PLAN.md`, other documents and files outside the project are never blocked. Set
`"big_edit_lines"` in `.delegate/config.json` to change the limit.

## Quick start

1. Install [opencode](https://opencode.ai) and check that `opencode run "hello"` answers.
2. Get claude-leash and put `delegate` on your `PATH`:

   ```sh
   git clone https://github.com/swapnilwaramwar/claude-leash
   ln -s "$PWD/claude-leash/delegate.py" ~/.local/bin/delegate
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
   claude plugin marketplace add swapnilwaramwar/claude-leash
   claude plugin install delegate@claude-delegate
   ```

5. Ask Claude for a feature. With the mod, Claude writes the step and its tests, starts `delegate run N`, and
   reviews the result. Without the mod, you run the same commands yourself.

You need Python 3.10 or newer. There are no other dependencies.

## Commands

Every command takes `--root DIR` (default: the current folder).

| Command | What it does |
|---|---|
| `delegate init [--no-global]` | Creates `AGENTS.md`, `PLAN.md`, `.delegate/config.json`, a `.delegate/` line in `.gitignore`, and opencode's global rules (`$XDG_CONFIG_HOME/opencode/AGENTS.md` or `~/.config/opencode/AGENTS.md`). Only where missing. `--no-global` skips the global rules. |
| `delegate run N [--model M] [--no-check] [--timeout S] [--idle S]` | Snapshots the project, runs opencode on Step N, streams the log, then checks. Returns 0 only when the worker exits 0, the watchdog did not stop it, and the check passes. Refuses (returns 2) when `PLAN.md` has no `## Step N:` or another run is going. |
| `delegate check N` | Checks the latest run of Step N again. First line: `Step N check: PASS` or `FAIL`. Returns 0 on PASS, 1 on FAIL, 2 when there is no run. |
| `delegate diff N` | Prints the `diff.patch` of the latest run of Step N. |
| `delegate status [--json]` | Shows the latest run: step, status, model, times, why it stopped, check result. |
| `delegate --version` | Prints the version. |

```sh
delegate run 4
delegate run 4 --model opencode/deepseek-v4.1-flash-free --idle 300
delegate check 4
delegate diff 4
delegate status --json
```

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

## Settings

`.delegate/config.json`:

```json
{
  "model": "opencode/deepseek-v4.1-flash-free",
  "test_command": ["python3", "-m", "unittest", "discover", "-s", "tests"],
  "timeout_seconds": 1800,
  "idle_seconds": 600,
  "big_edit_lines": 60
}
```

- `model`: the `--model` flag wins, then `DELEGATE_MODEL`, then this file, then the built-in default.
- `test_command`: the command that runs your full suite.
- `timeout_seconds` and `idle_seconds`: the watchdog limits. The `--timeout` and `--idle` flags win.
- `big_edit_lines`: the edit-size guard of the mod.

Environment variables:

- `DELEGATE_MODEL`: the model when `--model` is not given.
- `DELEGATE_OPENCODE`: the opencode program. Without it, `opencode` on your `PATH`, then `~/.opencode/bin/opencode`.
- `DELEGATE_HOME`: where `delegate run` writes `latest.json`, a pointer to the latest run in any project (default
  `~/.delegate`). The panel prefers the session's own project and follows this pointer when that has no run.

`delegate run` starts opencode with `PWD` set to the project root, with no input (stdin), and in its own process
group, so the watchdog can stop it and every process it started.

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
```

`run_id` is `STEP-<UTC time as %Y%m%dT%H%M%S%f>`, for example `2-20261204T120000123456`. If that folder already
exists, `-2`, then `-3`, and so on is added, so no two runs share one folder.

## Speed

The referee adds no waiting to a normal run:

- The watchdog only acts on a worker that is stuck. When the worker exits, `delegate` goes straight to the check.
- The snapshot uses `git ls-files`, which lists only changed and untracked files. Without git it walks the folder
  and skips `.git`, `node_modules`, `.venv`, `venv` and `__pycache__`.
- The diff only copies the files that were already changed before the run.

The test suite of this repository runs in about 15 seconds.

## Troubleshooting

**The run stopped: idle.** The worker printed nothing for `idle_seconds`. Run the same model by hand with
`opencode run --print-logs -m <model> "hello"`. If you see `Free usage limit reached` or `Your balance is empty`,
opencode is waiting on its provider and will not exit by itself: wait for the free quota to reset, add credit, or
switch model. If the worker is just slow, raise `idle_seconds` or pass `--idle`.

**"Invalid credential"**: a stored key with spaces in it breaks even free models. Remove the key or fix the
spaces, then try again.

**"Your balance is empty"**: use a free model, or add credit to your account.

**The panel shows another project's run.** The panel follows the session's own project when it has a
`.delegate/current.json`, and otherwise the latest run on the computer (`~/.delegate/latest.json`).

## Status and roadmap

This is v0.2. The next features (automatic retries, model fallback, `delegate cancel` and `delegate revert`, other
languages and test runners, other workers, parallel steps) are planned in [FEATURES_PLAN.md](FEATURES_PLAN.md),
under one rule: nothing may slow down the normal path.

claude-leash was built with itself: `PLAN.md` holds every step, and the Progress log holds every worker report and
review.

## Contributing

Issues and pull requests are welcome. Before you send one, run both test suites:

```sh
python3 -m unittest discover -s tests
claude plugin test mod
```

The tests never call the real opencode: they point `DELEGATE_OPENCODE` at a fake script.

## License

MIT, see [LICENSE](LICENSE).
