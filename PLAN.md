# PLAN.md: claude-opencode

**Goal:** a permanent setup where Claude plans and reviews, and opencode does the token-heavy work. Two parts:
- `delegate.py`: a command-line program that hands one `PLAN.md` step to opencode, logs the run live, and then
  runs the mechanical review checks (tests unchanged, only allowed files changed, suite passes, report in the
  right place, no headings deleted).
- `mod/`: a Claude Code mod (Claude builds it) with a live side panel that follows the run, a notification at the
  end, a `/delegate` command, and a system-prompt section that makes the workflow standing.

**How this plan runs:** Claude writes each step and its tests. opencode does one step per run. Claude reviews.

---

## Step 1: the `delegate.py` program

**Files you may edit:** `delegate.py` (new file)

**Done when:** `python3 -m unittest tests.test_cli -v` passes (all tests).

### Basics
- One file, Python 3.10+, standard library only. Shebang `#!/usr/bin/env python3`.
- `main(argv=None) -> int` parses arguments with `argparse` and returns the exit code; at the bottom,
  `if __name__ == "__main__": sys.exit(main())`. **Never call `sys.exit` inside `main`** (the tests call `main`).
- Every subcommand takes `--root DIR` (default: the current directory). All paths are relative to the root.
- Constants: `DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"`,
  `DEFAULT_TEST_COMMAND = ["python3", "-m", "unittest", "discover", "-s", "tests"]`,
  `PROMPT = "Read AGENTS.md and PLAN.md. Do Step {step} only, then append your report to the Progress log and stop."`
- Folder `.delegate/` under the root holds: `config.json` (optional), `current.json` (the latest run), and
  `runs/<run_id>/` with `before.json`, `opencode.log`, `check.json`. `run_id = f"{step}-{UTC time as %Y%m%dT%H%M%S}"`.
- Settings: `config.json` may hold `"model"` and `"test_command"` (a list of strings). Missing file or key: use the
  defaults. Model order: `--model` flag, then the `DELEGATE_MODEL` environment variable, then config, then default.
- The opencode program: the `DELEGATE_OPENCODE` environment variable, else `shutil.which("opencode")`, else
  `~/.opencode/bin/opencode`.
- Write every JSON file with `indent=2`.

### `delegate init`
Create, **only where missing** (never overwrite): `AGENTS.md` (from `templates/AGENTS.md` next to `delegate.py`,
with `{test_command}` replaced by the default test command joined with spaces), `PLAN.md` (a copy of
`templates/PLAN.md`), `.delegate/config.json` (`{"model": DEFAULT_MODEL, "test_command": DEFAULT_TEST_COMMAND}`).
Add the line `.delegate/` to `.gitignore` (create the file if needed) unless it is already a line there.
Works in a folder that is not a git repository. Print one line per file created. Return 0.

### `delegate run STEP [--model M] [--no-check]`
1. **Refuse (return 2, print why, start nothing)** when:
   - `PLAN.md` has no line starting with `## Step {STEP}:`;
   - `current.json` says `"status": "running"` and its `"pid"` is a live process (`os.kill(pid, 0)` succeeds).
2. Take the **snapshot** (see below) and write it to `runs/<run_id>/before.json`.
3. Write `current.json`: `{"step", "run_id", "status": "running", "model", "started" (ISO time), "ended": null,
   "exit_code": null, "pid": os.getpid(), "log": "<path of opencode.log relative to the root>", "check": null}`.
4. Run `[opencode, "run", "-m", model, "--title", f"Step {STEP}", PROMPT.format(step=STEP)]` with `cwd=root`,
   stdout and stderr merged. Read its output **line by line** as it arrives; for each line, remove ANSI escape
   codes (`re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line)`), write it to `opencode.log` and **flush right away**
   (the Claude Code panel follows this file live), and also print it.
5. When opencode exits: set `"ended"`, `"exit_code"`, and `"status"`: `"finished"` (exit 0) or `"failed"` (other).
6. Unless `--no-check`: run the check (below), store its verdict in `current.json` `"check"`, and when opencode
   exited 0 set `"status": "checked"`. A failed opencode run is still checked but keeps `"status": "failed"`.
7. Return 0 when opencode exited 0 and (with the check) the verdict passed; otherwise 1.

### The snapshot (in `before.json`)
`{"tests": {path: sha256}, "files": {path: sha256}, "headings": [...]}`, every path relative to the root with `/`.
- `tests`: every file under `tests/` (any depth), skipping `__pycache__` folders and `.pyc` files.
- `files`: every path printed by `git ls-files -m -o --exclude-standard` (run in the root), skipping paths under
  `.delegate/`; a listed path that is missing from disk gets the hash `null`.
- `headings`: every line of `PLAN.md` that starts with `#`, without its line ending.

### The check (`delegate check STEP`, and step 6 of `run`)
Use the `before.json` of the **latest run of STEP** (the newest `runs/<STEP>-*` folder); none: print why, return 2.
Take a new snapshot and compare:
- `tests_changed`: paths in both snapshots' `tests` whose hash differs; `tests_added`: only in the new one;
  `tests_removed`: only in the old one. `tests_unchanged` is true when all three are empty.
- `changed_files`: over the union of both snapshots' `files` keys, the paths whose hash differs or that are in
  only one of them, **plus** the changed test paths; minus `PLAN.md` and anything under `.delegate/`; sorted.
  (A file that was clean in git before the run and changed during it shows up only in the new listing, so it counts.)
- `allowed`: from `PLAN.md`, the section that starts at the line `## Step {STEP}:` and ends before the next line
  that starts with `## ` or `# `; in it, the first line containing `Files you may edit`; every text between
  backticks on that line, in order. No such line: `None`.
- `outside_allowed`: `changed_files` not in `allowed` and not under `tests/` (sorted). Empty when `allowed` is `None`.
- `suite`: run the test command in the root (capture output, timeout 900 s): `{"passed": exit code == 0,
  "ran": int from the last match of r"Ran (\d+) tests?" or None, "summary": the last line that is "OK" or starts
  with "FAILED", else "exit code N"}`.
- `report_found`: `PLAN.md` has a line starting with `### Step {STEP}` that comes after the line `## Progress log`
  with no line starting with `# ` or `## ` between them.
- `headings_removed`: lines in the old `headings` that are not in the new `PLAN.md`'s heading lines (in order).
- `passed`: `tests_unchanged` and not `outside_allowed` and `suite["passed"]` and `report_found` and not
  `headings_removed`.
Write the verdict (all the keys above plus `"step"`) to `runs/<run_id>/check.json`; when `current.json` is this
run, also store it there under `"check"`. Print a summary of at most 12 lines, first line exactly
`Step {STEP} check: PASS` or `Step {STEP} check: FAIL`, then one line per check. Return 0 when passed, else 1.

### `delegate status [--json]`
No `current.json`: print `no runs yet`, return 0. With `--json`: print the file's JSON. Otherwise print a few
lines: step, status, model, started, ended, and the check's PASS/FAIL. Return 0.

**Reviewer checks:** the log is flushed per line; `main` never calls `sys.exit`; nothing outside the standard library.

---

## Step 2: README

**Files you may edit:** `README.md` (new file)

**Change:** a README for a person who has not seen this project: what it is (one paragraph), install
(make `delegate` runnable: `ln -s <path>/delegate.py ~/.local/bin/delegate`, and install the mod, see "Install the
mod" in this plan once Claude writes it), the daily workflow (Claude writes the step and tests, `delegate run N`,
`delegate check N`, Claude reviews), every subcommand with an example, the `.delegate/` folder layout, settings
(`config.json`, `DELEGATE_MODEL`, `DELEGATE_OPENCODE`), and troubleshooting ("Invalid credential": a stored key with
spaces breaks even free models; "Your balance is empty": use the free model or add credit). Plain words, short
sentences. No marketing.

**Done when:** the full suite still passes, and Claude's review of the text.

---

## Step 3: a unique folder for every run

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** `run_id` has one-second precision, so two runs of one step in the same second share one
`runs/<run_id>/` folder and the second run overwrites the first one's `before.json` and `opencode.log`.

**Change:**
- In `delegate.py`, add `new_run_dir(root, step) -> tuple[str, Path]`. It makes the run's folder and returns
  `(run_id, run_dir)`.
  - `run_id = f"{step}-{UTC time as %Y%m%dT%H%M%S%f}"` (microseconds added; take the time with
    `datetime.now(timezone.utc)` so the tests can freeze it).
  - If `.delegate/runs/<run_id>` already exists, add `-2`, then `-3`, and so on, until the name is free.
  - Create the folder with `mkdir(parents=True, exist_ok=False)`, so two runs can never share one folder.
- `cmd_run` uses `new_run_dir` in place of its own `run_id` and `mkdir` lines. Nothing else in `cmd_run` changes.
- `perform_check` still picks the newest run by folder name. Do not change it: the new names sort after the
  old ones, and `-2` sorts after the name without a suffix.
- `README.md`: update the `run_id` sentence in the `.delegate/` layout section to the new format, with the
  example `2-20261204T120000123456` and one short sentence about the `-2` suffix.

**Done when:** `python3 -m unittest tests.test_run_id -v` passes, and the full suite passes.

---

## Step 4: a watchdog for the worker

**Files you may edit:** `delegate.py`

**Problem:** `cmd_run` waits for opencode with no limit. opencode can hang after a tool call or wait for an
answer on its input, and then `delegate run` never ends. It also shares delegate's input (stdin).

**Change (all in `delegate.py`, standard library only):**
- Constants: `DEFAULT_TIMEOUT_SECONDS = 1800`, `DEFAULT_IDLE_SECONDS = 600`.
- `PROMPT` becomes: `"Read AGENTS.md and PLAN.md. Do Step {step} only, then append your report to the Progress log
  and stop. You run unattended: never ask a question or wait for an answer."`
- `delegate init` also writes `"timeout_seconds"` and `"idle_seconds"` (the defaults) into a new `config.json`.
- `delegate run` takes `--timeout SECONDS` and `--idle SECONDS` (floats). Order for each: the flag, then
  `config.json` (`"timeout_seconds"`, `"idle_seconds"`), then the default.
- Start opencode with `stdin=subprocess.DEVNULL` and `start_new_session=True` (its own process group).
- Read its output in a **reader thread** (same per-line handling as now: strip ANSI, write, flush, print) that
  records the time of the last line. The main thread loops on `reader.join(timeout=0.2)` until the reader ends.
  When the reader ends (opencode closed its output), go straight on to `process.wait()`: **no extra waiting** on a
  normal run.
- In that loop, stop the worker when the run has lasted longer than `timeout`, or when no line has arrived for
  longer than `idle` (count from the start before the first line). To stop: `os.killpg(process.pid,
  signal.SIGTERM)`; if it has not exited after 5 seconds, `os.killpg(..., signal.SIGKILL)`. Ignore
  `ProcessLookupError`. Then join the reader and `process.wait()`.
- `current.json` gets a new key `"stopped_because"`: `null` normally, `"timeout"` or `"idle"` when the watchdog
  stopped the worker. A stopped run has `"status": "timed_out"` (also after the check), `"exit_code"` is what
  `process.wait()` returned, and the log keeps every line that arrived.
- A stopped run is still checked (unless `--no-check`) and `run` returns 1.
- `delegate status` prints `stopped: idle` or `stopped: timeout` when `"stopped_because"` is set.

**Done when:** `python3 -m unittest tests.test_watchdog -v` passes, and the full suite passes.

---

## Step 5: file checks that work without git

**Files you may edit:** `delegate.py`

**Problem:** `snapshot()` lists files with `git ls-files`. In a folder that is not a git repository that command
fails without raising, so `files` is empty and the "outside allowed" check silently passes everything.

**Change (in `delegate.py`):**
- In `snapshot()`, use git as now when `git ls-files -m -o --exclude-standard` exits 0. When it exits with another
  code, or `git` cannot be started (`OSError`), **walk the root folder** instead: every file (any depth), path
  relative to the root with `/`, value its sha256. While walking, do not enter folders named `.git`, `.delegate`,
  `__pycache__`, `node_modules`, `.venv` or `venv`, and skip files that end in `.pyc`. Prune those folders in
  `os.walk` (edit `dirnames` in place) so they are never read: a big `node_modules` must not slow the snapshot.
- The snapshot gets a new key `"files_source"`: `"git"` or `"walk"`.
- The verdict gets `"files_source"` from the **new** snapshot.
- In the check summary, when `files_source` is `"walk"`, print the line `files: no git repository, walked the
  folder` (the summary stays at most 12 lines).
- The comparison itself does not change: in walk mode every file is listed, so a changed file shows a changed hash.

**Done when:** `python3 -m unittest tests.test_nongit -v` passes, and the full suite passes.

---

## Step 6: a diff of every run, and `delegate diff`

**Files you may edit:** `delegate.py`

**Problem:** after a PASS the reviewer still has to work out what the worker changed. `git diff` mixes in Claude's
own uncommitted edits (the tests, the plan) and misses new files. The run should leave one compact patch.

**Change (in `delegate.py`, standard library only: `difflib`, `shutil`):**
- **Copies before the run.** Right after `delegate run` writes `before.json`, copy every file the snapshot lists
  that exists on disk (`files` with a non-null hash, and every path in `tests`) to `runs/<run_id>/before/<path>`.
  Skip a file larger than 1 MB (1,048,576 bytes). In git mode `files` holds only the changed and untracked
  files, so this is usually a handful of small files: it must not slow the start of a run.
- **The patch, at every check** (`perform_check`, so both `run` and `check` write it): for each path in the
  verdict's `changed_files`, in order:
  - old text: `runs/<run_id>/before/<path>` if it exists; else, in git mode, the output of
    `git show HEAD:<path>` when that exits 0 (a tracked file that was clean before the run); else empty (a new file).
  - new text: the file on disk, or empty if it is gone.
  - Decode both as UTF-8. If either is not UTF-8, write the line `Binary file <path> changed` instead of a diff.
  - Otherwise append `difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{path}", tofile=f"b/{path}")`,
    with `splitlines(keepends=True)`; make sure every diff line ends with `\n`.
  - Count added and removed lines per path (lines that start with `+` or `-` but not `+++` or `---`).
- Write the patch to `runs/<run_id>/diff.patch` (an empty file when nothing changed). `PLAN.md` is never in it,
  because it is never in `changed_files`.
- The verdict gets `"diff"`: the patch path relative to the root with `/` (for example
  `.delegate/runs/6-20261204T120000123456/diff.patch`), and `"diff_stat"`: `{path: [added, removed]}` for every
  path in the patch (binary files: `[0, 0]`).
- The check summary gets one line: `diff: <that path> (+A -R in N files)`, totals over `diff_stat`. The summary
  stays at most 12 lines.
- **`delegate diff STEP [--root DIR]`:** print the `diff.patch` of the latest run of STEP (the same folder
  `perform_check` picks). No run, or no `diff.patch` in it: print why and return 2. Otherwise return 0.

**Done when:** `python3 -m unittest tests.test_diff -v` passes, and the full suite passes.

---

## Step 7: one-command setup and a version

**Files you may edit:** `delegate.py`

**Problem:** a new user must also create opencode's global rules file by hand (the project `AGENTS.md` points to
it), and there is no way to see which version is installed.

**Change (in `delegate.py`):**
- Constant `VERSION = "0.2.0"`. `delegate --version` prints `delegate 0.2.0` and returns 0 (argparse
  `action="version"` raises `SystemExit`: catch it in `main` and return its code, so `main` still never exits).
- `delegate init` also installs opencode's global rules **only when the file is missing** (never overwrite):
  the target is `$XDG_CONFIG_HOME/opencode/AGENTS.md` when `XDG_CONFIG_HOME` is set, else
  `~/.config/opencode/AGENTS.md`. Its text is `templates/opencode-AGENTS.md` (next to `delegate.py`), copied as is.
  Create the parent folders. Print `created <full path>` like the other files.
- `delegate init --no-global` skips that file.

**Done when:** `python3 -m unittest tests.test_setup -v` passes, and the full suite passes.

---

## Step 8: the README for GitHub

**Files you may edit:** `README.md`

**Change:** rewrite `README.md` for people who find the project on GitHub. The project's public name is
**claude-opencode**; the command stays `delegate`; the Claude Code mod is `delegate` in the marketplace
`claude-opencode`. Keep every fact that is in the current README (commands, settings, troubleshooting), and add
what Steps 3-7 changed. Plain words, short sentences, no marketing words ("revolutionary", "blazing", "seamless").
Sections, in this order:
1. `# claude-opencode` and one bold line: **Claude plans. A free model writes the code. A referee makes sure it
   didn't cheat.** Then 4 badges as plain Markdown images: the GitHub Actions badge
   `https://github.com/swapnilwaramwar/claude-opencode/actions/workflows/tests.yml/badge.svg` (linked to the Actions
   page), and from shields.io: license MIT, Python 3.10+, "dependencies: none".
2. **Why** (5-7 lines): frontier-model tokens are expensive; cheap and free models are good at typing code but
   cut corners (they edit the tests, touch files they should not, skip steps, or hang). claude-opencode lets Claude
   keep the thinking (plan, tests, review) and hands the typing to opencode with a free model, then checks the
   result with a program, not with trust.
3. **How it works**: a small ASCII diagram in a code block: Claude writes the PLAN.md step + failing tests →
   `delegate run N` → opencode (free model) edits → the referee checks → Claude reviews `delegate diff N`.
4. **What the referee checks** as a table (check, what it catches): tests unchanged (sha256 of every file in
   `tests/`), only allowed files changed (the step's "Files you may edit" line; works without git too), full suite
   passes, report written in the Progress log, no plan headings deleted, a watchdog (idle and total time limits),
   and the `diff.patch` of exactly what the worker changed.
5. **The live panel**: one paragraph on the Claude Code mod (live log, PASS/FAIL header, one toast, `/delegate`,
   the edit-size guard that sends edits over 60 lines of code back to the workflow, `big_edit_lines` to change
   it). Include the image `docs/panel.png` with alt text.
6. **Quick start**: install opencode (link https://opencode.ai), `git clone https://github.com/swapnilwaramwar/claude-opencode`,
   `ln -s "$PWD/claude-opencode/delegate.py" ~/.local/bin/delegate`, `delegate init` in a project, install the mod
   (in a terminal: `claude plugin marketplace add swapnilwaramwar/claude-opencode` then
   `claude plugin install delegate@claude-opencode`; or the same with `/plugin` inside Claude Code), then a
   first step.
7. **Commands**: `init`, `run`, `check`, `diff`, `status`, `--version`, each with a one-line example and the
   flags (`--root`, `--model`, `--no-check`, `--timeout`, `--idle`, `--json`, `--no-global`).
8. **Writing a step**: a short example of a `## Step N:` section with its `**Files you may edit:**` line.
9. **Settings**: `.delegate/config.json` keys (`model`, `test_command`, `timeout_seconds`, `idle_seconds`,
   `big_edit_lines`), `DELEGATE_MODEL`, `DELEGATE_OPENCODE`, `DELEGATE_HOME`.
10. **The `.delegate/` folder** layout (as now, plus `before/` and `diff.patch`).
11. **Speed**: the referee adds no waiting to a run: the watchdog only acts on a stuck worker, the snapshot uses
    `git ls-files` (or a folder walk that skips `node_modules`, `.venv` and similar), and the diff only copies the
    files that were already changed before the run.
12. **Troubleshooting** (keep the current entries; add "the run stopped: idle" → raise `idle_seconds` or `--idle`).
13. **Status and roadmap**: v0.2, link to `FEATURES_PLAN.md`. **Contributing**: issues and pull requests welcome;
    run `python3 -m unittest discover -s tests` and `claude plugin test mod`. **License**: MIT, see `LICENSE`.

**Done when:** the full suite passes, and Claude's review of the text.

---

## Step 9: a fallback model, and fail fast on provider errors

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** when the model's provider refuses (quota, empty balance, bad key, rate limit), opencode prints the
error only to its debug log, prints nothing else and never exits. The watchdog then waits the whole
`idle_seconds` (600 s). There is also no second model to try.

**Change (in `delegate.py`, standard library only):**
- Constant `DEFAULT_FALLBACK_MODELS = ["opencode/nemotron-3.5-super-vl-free"]`. `delegate init` also writes
  `"fallback_models"` (that list) into a new `config.json`. The list comes from `config.json`
  `"fallback_models"` when the key is there (an empty list means no fallback), else the default.
- The opencode command gets three more arguments **at the end**, after the prompt:
  `"--print-logs", "--log-level", "ERROR"`. Its stderr stays merged into the log as now.
- **A provider error** is an output line that contains `stream error`, does **not** contain `agent=title` (the
  title helper fails harmlessly on paid models), and contains one of these texts (case ignored):
  `Free usage limit reached`, `Your balance is empty`, `Invalid credential`, `rate limit`, `insufficient_quota`.
  Put the texts in a module constant `PROVIDER_ERRORS`.
- When the reader thread sees a provider error, the main loop stops the worker **at once** (same stop path as the
  watchdog: SIGTERM to the group, SIGKILL after 5 s). Then:
  - if no file changed since the run started (a new `snapshot(root)` has the same `files` and `tests` as
    `before.json`) and a fallback model is left that was not tried yet, write the line
    `--- delegate: <model> failed (<the matched text>); switching to <next model> ---` to the log (and print it),
    set `current.json` `"model"` to the next model, and start opencode again with it, into the **same**
    `opencode.log` (append). The watchdog clocks start again for the new attempt.
  - otherwise stop: `"stopped_because": "provider_error"`, `"status": "provider_error"` (also after the check),
    and `"provider_error"`: the matched text. The run is still checked unless `--no-check`, and returns 1.
- `current.json` gets `"models_tried"`: every model started, in order (one entry on a normal run), and
  `"provider_error": null` on a run without one.
- `delegate run --no-fallback` never switches model.
- `delegate status` prints `models tried: a, b` when more than one model was tried, and
  `provider error: <text>` when it is set.
- **Speed:** a normal run must not wait any longer than now. Reading the log lines for the error texts is a plain
  substring test per line.
- `README.md`: add `fallback_models` to the Settings section (example and one line), `--no-fallback` to the
  `run` row of the Commands table, and one row "Provider errors" to the "What the referee checks" table: a quota,
  balance, key or rate-limit error stops the worker at once and moves to the next model in `fallback_models`.

**Done when:** `python3 -m unittest tests.test_fallback -v` passes, and the full suite passes.

---

## Step 10: bounded auto-retry on mechanical failures (`--retries N`)

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** when a check fails only because one test fails or the report is missing, Claude spends a whole turn
to say so. The worker can fix that itself if it gets the failing lines back, in the same opencode session.

**Change (in `delegate.py`, standard library only):**
- Constant `DEFAULT_RETRIES = 0`. `delegate run --retries N` (int). The number comes from the flag, else
  `config.json` `"retries"`, else `DEFAULT_RETRIES` (function `resolve_retries(root, flag)`, like
  `resolve_idle`). `delegate init` also writes `"retries": 0` into a new `config.json`.
- `run_suite` also returns `"tail"`: the last 40 lines of the test command's combined output, joined with `\n`
  (`""` when the command timed out).
- New function `failed_checks(verdict)`: the names of the failed checks, in this order: `"tests_unchanged"`
  (tests changed, added or removed), `"outside_allowed"`, `"suite"`, `"report"` (report not found),
  `"headings"` (headings removed). An empty list means the check passed.
- **When to retry:** after the check of an attempt (never with `--no-check`), retry when **all** hold: fewer
  than N retries used; the attempt was not stopped (`stopped_because` is `None`); `failed_checks` is not empty
  and holds **only** `"suite"` and/or `"report"`. A changed test, a file outside the list or a removed heading
  never retries: that is Claude's to review.
- **The session:** new function `find_session(root, step, since_ms)`. It runs
  `[find_opencode(), "session", "list", "--format", "json", "-n", "20"]` (cwd `root`, env `PWD` = the resolved
  root, like `run_worker`; output captured, not logged; timeout 30 s), parses the JSON list and returns the
  `"id"` of the entry with the largest `"created"` among those whose `"directory"` equals `str(root.resolve())`,
  whose `"title"` is `"Step <step>"` and whose `"created"` (milliseconds) is at least `since_ms - 1000`.
  It returns `None` on any error or when nothing matches. `since_ms` is the time the run started, in
  milliseconds. It is called only when a retry starts, so a passing run never pays for it. Never use `--continue`.
- **The retry command:** `[find_opencode(), "run", "-m", <the model the last attempt used>, "--title",
  "Step <step>", "--session", <id>, <retry prompt>, "--print-logs", "--log-level", "ERROR"]`. Without a session
  id, leave out `"--session", <id>` (a fresh session). A retry never switches model; a provider error during a
  retry stops the run as now (`provider_error`).
- **The retry prompt** (module constant `RETRY_PROMPT`, filled with `str.format`):
  `"The check of Step {step} failed. Fix only what is listed below, make sure your report for Step {step} is in
  the Progress log of PLAN.md, and stop. Never edit tests/ or files outside the step's list. You run unattended:
  never ask a question or wait for an answer.\n\nFailed checks:\n{failures}\n\nLast 40 lines of the test output:\n{tail}"`.
  `{failures}` has one line per failed check: `- suite: <suite summary>` and/or
  `- report: no "### Step <step>" report in the Progress log of PLAN.md`. `{tail}` is the suite's `"tail"`.
- **Folders:** attempt 1 uses the run folder exactly as now. Attempt k (k = 2, 3, ...) gets
  `runs/<run_id>/attempt-<k>/` with its own `opencode.log`, `before.json` and `before/` (a `snapshot` and
  `copy_before_files` taken when that attempt starts) and `check.json` (a copy of the run's `check.json` after
  that attempt's check). The check itself still compares against the run's **first** `before.json`, so
  `runs/<run_id>/check.json` and `diff.patch` always describe the whole run.
- **`current.json`:** `"retries"`: N; `"attempts"`: a list with one entry per checked attempt,
  `{"attempt": k, "log": <log path relative to root>, "passed": <bool>, "failed": <failed_checks>}`
  (`[]` before the first check and on a `--no-check` run). When a retry starts: `"log"` points at the new
  attempt's log (so the panel follows it) and `"status"` is `"running"` again. Write and print the line
  `--- delegate: check failed (<failed names joined by ", ">); retry <r> of <N> ---` at the top of the new
  attempt's log (r = 1, 2, ...).
- The final status and the exit code come from the last attempt, as now (`0` only when its check passed).
- `delegate status` prints `attempts: <count>` when more than one attempt ran.
- **Speed:** zero on a passing run: no `session list`, no extra snapshot, no extra suite run.
- `README.md`: add `retries` to the Settings section (example and one line), `--retries N` to the `run` row of
  the Commands table, and one paragraph "Auto-retry" (when it retries, when it never does, the `attempt-<k>/`
  folders).

**Done when:** `python3 -m unittest tests.test_retry -v` passes, and the full suite passes.

---

## Step 11: scoped handoff: send the step, not the whole plan

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** cheap models spend several turns reading a long `PLAN.md` full of finished steps before they start.

**Change (in `delegate.py`, standard library only):**
- New function `step_text(root, step)`: the lines of `## Step <step>:` up to (not including) the next line that
  starts with `## ` or `# `, joined with `\n` and stripped of blank lines at both ends; `None` when there is no
  such step. `allowed_files` keeps its behaviour (it may use `step_text`).
- `PROMPT` becomes: `"Read AGENTS.md. Do Step {step} only: its text is below, so do not read the other steps of
  PLAN.md. When done, append your report to the Progress log of PLAN.md and stop. You run unattended: never ask
  a question or wait for an answer.\n\n{step_text}"`. It still contains `Do Step {step} only`.
- The opencode command attaches every file of the step's "Files you may edit" list that exists as a file:
  `"--file", <path>` pairs, in the list's order, placed **after the prompt and before** `"--print-logs"` (so the
  command still starts with `run -m <model> --title "Step N" <prompt>` and ends with
  `--print-logs --log-level ERROR`). Missing files, folders and paths outside the root are skipped. No list
  means no `--file`. At most 10 files and none over 200 KB (skipped), so the prompt never explodes.
- The retry command (Step 10) gets no `--file`: the session already has them.
- **Speed:** a few stat calls; the prompt is built once per run.
- `README.md`: one sentence in "How it works": the worker gets only its step's text and the files it may edit.

**Done when:** `python3 -m unittest tests.test_scoped -v` passes, and the full suite passes.

---

## Step 12: `delegate cancel`

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** the only way to stop a worker that went the wrong way is to find and kill its process by hand. Then
no log end, no check and no status are written.

**Change (in `delegate.py`, standard library only):**
- `delegate cancel [--no-check] [--root R]`. When `.delegate/current.json` does not say `"status": "running"` with
  a live `"pid"`, print `No run in progress` and return 2.
- Otherwise it writes the request file `.delegate/cancel.json`: `{"requested": <now_iso()>, "no_check": <bool>}`,
  then waits (checking every 0.2 s, at most 20 s) until `current.json` no longer says `"running"`, prints
  `Cancelled Step <step>` and returns 0. If the run still says `"running"` after 20 s, print
  `The run did not stop within 20 s` and return 1.
- `run_worker` gets one more parameter, `cancel_path`. Its watchdog loop (already every 0.2 s) stops the worker
  when that file exists, by the same stop path as the watchdog, with `stopped_because = "cancelled"`. The wait
  after the worker closed its output also checks the file every 0.2 s (in slices, not one long `wait`).
- `cmd_run`: deletes a stale `.delegate/cancel.json` before the first attempt. After a cancel: no fallback model,
  no retry, `"status": "cancelled"` (also after the check), `"stopped_because": "cancelled"`. The log is kept as
  it is. The run is checked unless `run --no-check` was given or the request says `"no_check": true`. It
  deletes `.delegate/cancel.json` before it returns, and returns 1.
- `delegate status` shows `stopped: cancelled` (the existing `stopped:` line).
- **Speed:** one `exists()` call per watchdog tick (0.2 s). A normal run waits no longer than now.
- `README.md`: `delegate cancel [--no-check]` row in the Commands table; `cancelled` in the list of statuses if
  there is one.

**Done when:** `python3 -m unittest tests.test_cancel -v` passes, and the full suite passes.

---

## Step 13: `delegate revert STEP`

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** when a worker goes off the rails, undoing its edits by hand without losing Claude's own uncommitted
tests and plan is error-prone. Every run already stores what is needed to undo it.

**Change (in `delegate.py`, standard library only):**
- `delegate revert STEP [--root R]`.
  - When `current.json` says `"status": "running"` with a live `"pid"`: print `A run is in progress (pid <pid>)`
    and return 2.
  - The run is `latest_run_dir(root, STEP)`. No run: `No run found for Step <STEP>`, return 2. No `check.json`
    in it: `No check for Step <STEP>: run "delegate check <STEP>" first`, return 2.
- Paths to undo: the `changed_files` of that run's `check.json`, **except** `PLAN.md`, anything under `tests/`
  and anything under `.delegate/`. Each path, in sorted order, using the run's `before.json` (`old`) and
  `before/` folder:
  1. `before/<path>` exists: copy it back (create parent folders). Print `restored <path>`.
  2. else the path is in `old["files"]` with the value `None` (it was gone before the run): delete it if it is
     there now. Print `deleted <path>`.
  3. else the path is in `old["files"]` with a hash (a file over 1 MB, never copied): leave it. Print
     `skipped <path> (no copy)`.
  4. else, when `old["files_source"] == "git"`: the file was clean before the run. If `git show HEAD:<path>`
     succeeds, write those bytes back (`restored <path>`); otherwise the worker added it: delete it
     (`deleted <path>`).
  5. else (a walked folder, and the path was not there): the worker added it: delete it (`deleted <path>`).
- Remove folders left empty by a delete, up to (not including) the root.
- Print `Reverted Step <STEP>: <n> restored, <m> deleted, <k> skipped` last, and return 0.
- **Speed:** works only on the listed paths; no snapshot of the whole project.
- `README.md`: a `delegate revert N` row in the Commands table: what it restores, that it never touches
  `PLAN.md` or `tests/`, and that it refuses during a run.

**Done when:** `python3 -m unittest tests.test_revert -v` passes, and the full suite passes.

---

## Step 14: tests in any folder (`test_globs`)

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** the referee only protects `tests/`. In a Go, JavaScript or pytest project the tests live in
`foo_test.go`, `src/__tests__/`, `a.spec.ts` or `test_x.py` next to the code, so a worker could edit them unseen.

**Change (in `delegate.py`, standard library only):**
- Constant `DEFAULT_TEST_GLOBS = ["tests/**", "test/**", "**/__tests__/**", "**/*_test.go", "**/*.spec.*",
  "**/*.test.*", "**/test_*.py"]`. `resolve_test_globs(root)`: `config.json` `"test_globs"` when the key is
  there, else the default. `delegate init` writes `"test_globs"` (the default) into a new `config.json`.
- `glob_match(rel, pattern)`: `True` when the whole POSIX path `rel` matches `pattern`, where `**/` matches
  zero or more folders (so `**/test_*.py` matches `test_x.py` at the root and `a/b/test_x.py`), any other `**`
  matches anything, `*` matches any run of characters except `/`, `?` matches one character except `/`, and every
  other character is literal (build a regular expression; compile once per pattern with `functools.lru_cache`).
- `is_test_path(rel, globs)`: `True` when `glob_match(rel, glob)` for one of the globs. Paths under `.delegate/`
  are never tests.
- `snapshot(root)`: `"tests"` holds the SHA-256 of every **existing file** whose path is a test path.
  - Git mode: list the candidates with **one more** call, `git ls-files -c -o --exclude-standard` (tracked plus
    untracked, not ignored), and filter them. Keep the existing `ls-files -m -o` call for `"files"`.
  - Walk mode: filter the paths `walk_files` already found (no second walk).
  - Skip `__pycache__` folders and `.pyc` files as now.
- `compute_verdict`: the "outside allowed" check skips test paths (`is_test_path`) instead of only `tests/`.
- Every other place that treats `tests/` specially in `delegate.py` uses `is_test_path` with the project's
  globs (for example `delegate revert`, which must never touch a test file).
- **Speed:** one extra `git ls-files` call per snapshot; no walk in git mode. A snapshot of a git repo with 2,000
  files stays under 1 s on this machine (the test checks it).
- `README.md`: `test_globs` in the Settings section (example and one line), and the "Tests unchanged" row of
  "What the referee checks" names the default globs.

**Done when:** `python3 -m unittest tests.test_globs -v` passes, and the full suite passes.

---

## Step 15: globs in "Files you may edit"

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** a step that touches many files of one kind (every handler in `src/api/`) must list each file by name.

**Change (in `delegate.py`, standard library only):**
- A backticked entry of the "Files you may edit" line that contains `*` or `?` is a **pattern**; every other
  entry is an exact path, as now. New function `is_allowed(rel, allowed)`: `True` when `rel` equals an exact
  entry or `glob_match(rel, pattern)` is true for a pattern entry (the same `glob_match` as Step 14: `*` never
  crosses `/`, `**` does).
- `compute_verdict`: the "outside allowed" check uses `is_allowed`. `"allowed"` in the verdict stays the raw list.
- `attach_args` (Step 11) skips pattern entries: only exact paths are attached.
- **Speed:** a few regular-expression matches per changed file.
- `README.md`: in "Writing a step", one sentence and an example (`src/api/*.ts`, `lib/**`).

**Done when:** `python3 -m unittest tests.test_allowed_globs -v` passes, and the full suite passes.

---

## Step 16: test runners other than unittest

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** `delegate init` always writes the unittest command, and the suite line only understands unittest's
`Ran N tests` / `OK` / `FAILED`. A pytest, JavaScript, Go or Rust project gets `suite: exit code 1` and no count.

**Change (in `delegate.py`, standard library only):**
- New function `detect_test_command(root)`, checked in this order, first match wins:
  1. `pyproject.toml` whose text contains `pytest` -> `["python3", "-m", "pytest", "-q"]`
  2. `package.json` with a `scripts.test` string that is not npm's placeholder (it does not contain
     `no test specified`) -> `["npm", "test", "--silent"]` (a `package.json` that is not valid JSON is skipped)
  3. `go.mod` -> `["go", "test", "./..."]`
  4. `Cargo.toml` -> `["cargo", "test"]`
  5. else `list(DEFAULT_TEST_COMMAND)`.
- `delegate init` writes `detect_test_command(root)` as `"test_command"` of a new `config.json`, and puts the same
  command (joined with spaces) into the new `AGENTS.md` (`{test_command}`).
- New function `parse_suite(output, code)` returning `(ran, summary)`; `run_suite` uses it. `ran` is an `int` or
  `None`; the exit code stays the only source of truth for `"passed"`. Rules, tried in this order:
  - **unittest** (only when the output has a `Ran N tests` line): the last `Ran N tests` gives `ran`; summary is
    the last line that is `OK` or starts with `FAILED` (as now), else `exit code <code>`.
  - **pytest:** the last line that, with `=` characters and spaces stripped from both ends, **fully** matches
    `\d+ \w+(, \d+ \w+)* in [\d.]+s` optionally followed by ` (<h:mm:ss>)` (pytest's final line): `ran` = its
    passed + failed + errors (`error` or `errors`); summary = that stripped line, for example
    `1 failed, 4 passed in 0.12s`. (The full match keeps cargo's `... finished in 0.00s` out.)
  - **jest:** the last line starting with `Tests:` (after stripping spaces): `ran` = its `N total`; summary =
    that line with runs of spaces squeezed to one, for example `Tests: 1 failed, 3 passed, 4 total`.
  - **vitest:** the last line that starts with `Tests` and ends with `(N)`: `ran` = N; summary = the line
    squeezed, for example `Tests 1 failed | 2 passed (3)`.
  - **cargo test:** every line `test result: ok. N passed; M failed; ...` (or `FAILED.`): `ran` = the sum of all
    passed and failed; summary = `cargo: <passed> passed; <failed> failed`.
  - **go test:** lines `ok  <pkg> ...` and `FAIL <pkg> ...` / `FAIL\t<pkg>`: `ran` = the number of `--- PASS:`
    plus `--- FAIL:` lines when there are any, else `None`; summary = `go: <k> ok, <f> FAIL` (packages).
  - none of these: `ran = None`, summary `exit code <code>`.
- `run_suite`: a test command that cannot start (`OSError`, for example `go` not installed) gives
  `passed: False`, `ran: None`, summary `cannot start: <first word of the command>` instead of a crash.
- **Speed:** a few regular expressions over the output, once per check.
- `README.md`: in Settings, one line saying `delegate init` picks the test command (the five rules, short).

**Done when:** `python3 -m unittest tests.test_runners -v` passes, and the full suite passes.

---

## Step 17: a pluggable worker (`runner`)

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** free tiers move between opencode, Codex and Gemini. The referee never trusted the worker, so it can
drive any command-line agent; only the command that starts the worker is opencode-specific.

**Change (in `delegate.py`, standard library only):**
- `config.json` `"runner"`: absent or `"opencode"` = today's behaviour, unchanged. Otherwise a preset name or an
  argv template (a list of strings). Module constant `RUNNER_PRESETS` (each verified with the tool's `--help`):
  - `"codex"`: `["codex", "exec", "-m", "{model}", "--sandbox", "workspace-write", "{prompt}"]`
  - `"gemini"`: `["gemini", "-m", "{model}", "--approval-mode", "auto_edit", "-p", "{prompt}"]`
- `resolve_runner(root)`: returns `"opencode"`, or the template list (a preset name becomes its list). An unknown
  name, a value that is neither a string nor a list of strings, or a template without the text `{prompt}` in any
  element raises `ValueError` with a clear message. `cmd_run` catches it before anything starts, prints
  `Bad "runner" in .delegate/config.json: <message>` and returns 2.
- A template command is built by replacing, in every element, `{model}` with the model, `{title}` with
  `Step <step>` and `{prompt}` with the prompt (`str.replace`, never `str.format`: a prompt may hold braces).
  For a template runner: no `--file`, no `--print-logs`, no `--session` and no `find_session` call (those are
  opencode features); a retry starts the template again with the retry prompt. Fallback models, the watchdog,
  provider-error detection, retries, cancel and the check all work as now.
- `current.json` gets `"runner"`: `"opencode"`, the preset name, or `"custom"`.
- **Speed:** nothing changes on the opencode path.
- `README.md`: a short "Other workers" section: the two presets, a custom template example, what the referee
  still checks, and that `codex` and `gemini` must be installed and signed in by the user.

**Done when:** `python3 -m unittest tests.test_runner_presets -v` passes, and the full suite passes.

---

## Step 18: parallel steps in git worktrees (`run --worktree`)

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** independent steps run one after another, so two or three free-model runs that could overlap take
two or three times as long.

**Change (in `delegate.py`, standard library only):**
- `delegate run N --worktree` (git projects only; otherwise print `--worktree needs a git repository` and
  return 2). Claude starts several of these at the same time, one per independent step.
- **Start:** `wt = root/.delegate/worktrees/<step>-<UTC stamp with microseconds>` (add `-2`, `-3` if it exists).
  `git worktree add --detach <wt> HEAD`. Then copy Claude's uncommitted state into it: for every entry of
  `snapshot(root)["files"]`, copy `root/<path>` to `wt/<path>` (create folders) when its hash is not `None`,
  else delete `wt/<path>`. Copy `root/.delegate/config.json` to `wt/.delegate/config.json` when it exists.
  Print `worktree: <wt relative to root>`.
- **Run:** call `cmd_run` in-process with the same arguments but `root = wt` and `worktree = False`. The inner
  run keeps everything it does today (its own `wt/.delegate/current.json`, runs folder, check, retries). The
  main tree's `.delegate/current.json` is not written, so worktree runs never block each other or a normal run.
- **Merge back**, only when the inner run returned 0 (check passed). Under a lock (`root/.delegate/merge.lock`,
  created with `os.open(..., O_CREAT | O_EXCL)`, retried every 0.1 s for up to 30 s, always removed after):
  - The paths: the inner check's `changed_files` plus `PLAN.md`.
  - For each path: `base` = the inner run's `before/<path>` copy, else `git show HEAD:<path>` in the worktree,
    else "missing"; `theirs` = the worktree's file now (or "missing"); `ours` = the main tree's file now (or
    "missing").
    - `ours == base`: the result is `theirs`. `theirs == base`: the result is `ours`.
    - otherwise, when all three exist as text: `git merge-file -p <ours> <base> <theirs>` on temporary copies
      (exit code 0 = clean result in stdout; > 0 = conflicts). Anything else (a delete on one side and an edit
      on the other, binary content, conflicts) is a **conflict**.
    - `PLAN.md` is merged with `git merge-file -p --union` instead: reports are only appended, and two steps
      that finish together append theirs at the same place, so both sides' lines are kept and it never conflicts.
  - Work out every result first. If any path conflicts: change **nothing** in the main tree, keep the
    worktree, print `not merged: conflict in <paths>; the worktree is kept: <wt>` and return 1.
  - Otherwise write every result (a "missing" result deletes the file), copy the inner run folder
    `wt/.delegate/runs/<run_id>/` to `root/.delegate/runs/<run_id>/`, remove the worktree with
    `git worktree remove --force <wt>`, print `merged Step <N> from its worktree: <k> files` and return 0.
- When the inner run did not return 0: keep the worktree, print
  `not merged: the check did not pass; the worktree is kept: <wt>` and return the inner code.
- **Speed:** a normal run (without `--worktree`) does not change at all.
- `README.md`: a "Parallel steps" section: when to use it (independent steps, different files), what is copied
  into the worktree, the merge rules, and what happens on a conflict or a failed check.

**Done when:** `python3 -m unittest tests.test_worktree -v` passes, and the full suite passes.

---

## Step 19: time, turns, tokens and cost of every run

**Files you may edit:** `delegate.py`, `README.md`

**Problem:** the project exists to save Claude's tokens, but nothing records what a run cost or how many turns the
worker took, so a change like Step 11 cannot be measured.

**Change (in `delegate.py`, standard library only):**
- `current.json` gets `"elapsed_seconds"`: the seconds from the first worker start to the end of the last worker
  attempt (all attempts), rounded to 0.1, written when the run ends (`null` before).
- New function `collect_usage(root, step, since_ms)`: runs `opencode session list --format json -n 20` like
  `find_session`, takes **every** session of this folder with title `Step <step>` created at or after
  `since_ms - 1000`, runs `[find_opencode(), "export", <id>]` for each (cwd root, env `PWD`, output captured,
  timeout 30 s), parses the JSON object that starts at the first `{` of the output, and sums over all messages
  whose `info.role` is `"assistant"`: `turns` (their count), `tokens` (`info.tokens.total`), `input`, `output`
  (`info.tokens.input` / `.output`) and `cost` (`info.cost`; missing values count as 0). Returns
  `{"sessions": <n>, "turns": .., "tokens": .., "input": .., "output": .., "cost": ..}` (cost rounded to 6
  places), or `None` when no session was found or every export failed. It never raises.
- **Opt-in (changed during review):** only when `config.json` has `"usage": true`, which `delegate init` writes
  into a new `config.json`. Without it a run makes no extra opencode call (Step 10's promise that a passing run
  pays nothing, and every older test fake, depend on that). `elapsed_seconds` is always recorded.
- **When:** only for the `opencode` runner (a template runner gets `"usage": null` and no export call). Start
  `collect_usage` in a background thread as soon as a worker attempt ends, so it runs **while** that attempt's
  check runs. If a retry follows, start a new collection after the retry's worker ends (the last one wins).
  Join the last thread (at most 10 s) before the run returns. With `--no-check` it is joined at once.
- `current.json` gets `"usage"` (the dict or `null`), and the run folder gets `usage.json` with the same value.
- `delegate status` prints `elapsed: <seconds>s` and, when set,
  `usage: <turns> turns, <tokens> tokens (<input> in, <output> out), $<cost with 2 decimals>`.
- `delegate status --all`: one line per step that has runs in `.delegate/runs/`, in step order:
  `Step <N>: <runs> runs, last <PASS|FAIL|no check>, <total turns> turns, <total tokens> tokens, $<total cost>`,
  read from each run folder's `check.json` and `usage.json` (missing ones count as 0).
- **Speed:** the collection overlaps the check, so a run whose suite takes longer than the export waits no longer
  than now (the test checks it with a 1 s export and a 1.2 s suite).
- `README.md`: the new `current.json` keys in "The `.delegate/` folder", the `status --all` row in Commands.

**Done when:** `python3 -m unittest tests.test_usage -v` passes, and the full suite passes.

---

## Progress log

<!-- opencode adds one report per step here, after the last ### report. -->

### Step 1: the `delegate.py` program: DONE
- Changed: `delegate.py`: new file with `init`/`run`/`check`/`status`, snapshots, live ANSI-stripped logging, suite parsing, and progress-report checks.
- Step tests: 21 passed / 0 failed   Full suite: 21 passed / 0 failed
- Not done or unsure: none
- Reviewer should look at: `run_id` uses second precision, so two runs in the same second reuse the same `runs/<run_id>/` folder.

### Step 2: README: DONE
- Changed: `README.md`: new file covering what it is, install, the daily workflow, every subcommand with examples, the `.delegate/` layout, settings, and troubleshooting.
- Step tests: none (Step 2 has no test file)   Full suite: 23 passed / 0 failed
- Not done or unsure: PLAN.md has no "Install the mod" section yet, so the README describes installing the `mod/` plugin in general terms instead of quoting it.
- Reviewer should look at: the "Install the mod" wording, since the section the step points to is not written yet.

### Review (Claude, after Steps 1-2): DONE
- Step 1 (`delegate.py`) passed review: 21/21 at first, standard library only, log flushed per line, `sys.exit` only at the bottom.
- Added (Claude): `~/.delegate/latest.json` pointer written by `run` (`DELEGATE_HOME` overrides; tests use a temporary folder), so the panel follows runs in any project. Test: `test_latest_run_pointer_for_the_panel`.
- Bug found by the first real run: opencode reads its project from `PWD`, which still named the caller's folder, so Step 2 ran in another project and added a stray report there (removed; backup kept). `delegate check` caught it (`report found: False`). Fix: `run` passes `PWD=<root>`. Test: `test_opencode_sees_the_project_as_its_folder`. Suite: 23/23.
- Step 2 (README) re-run through `delegate`: check PASS. Claude added the real mod install commands and the `latest.json` / `PWD` notes.
- Installed: `~/.local/bin/delegate` links to `delegate.py`; mod installed with `claude plugin install delegate@claude-delegate` (since v0.2.1: `delegate@claude-opencode`; user scope, read from `mod/`).

### Step 3: a unique folder for every run: DONE
- Changed: `delegate.py`: added `new_run_dir(root, step)` (microsecond run_id, `-2`/`-3` suffix on collision, `mkdir(exist_ok=False)`) and `cmd_run` now uses it.
- Changed: `README.md`: updated the `run_id` format to microseconds with example `2-20261204T120000123456` and a sentence on the `-2` suffix.
- Step tests: 5 passed / 0 failed   Full suite: 28 passed / 0 failed
- Not done or unsure: none
- Reviewer should look at: the suffix loop in `new_run_dir`, since `perform_check` relies on `-2` sorting after the base name.

### Step 4: a watchdog for the worker: DONE
- Changed: `delegate.py`: added `DEFAULT_TIMEOUT_SECONDS`/`DEFAULT_IDLE_SECONDS`, the unattended `PROMPT`, timeout/idle resolution, init config keys, a reader thread with a timeout/idle watchdog that kills the process group, `stopped_because` state and `timed_out` status, and the `status` stopped line.
- Step tests: 9 passed / 0 failed   Full suite: 37 passed / 0 failed
- Not done or unsure: none
- Reviewer should look at: the main-thread watchdog loop and the SIGTERM/SIGKILL stop path, since that is where a normal run could be slowed down or a hang missed.

### Step 5: file checks that work without git: DONE
- Changed: `delegate.py`: `snapshot()` now falls back to `walk_files()` when git exits non-zero or cannot start, pruning heavy folders and `.pyc` files, and records `files_source` (`git`/`walk`).
- Changed: `delegate.py`: the verdict carries `files_source` and the check summary prints the walked-folder line.
- Step tests: 6 passed / 0 failed   Full suite: 44 passed / 0 failed
- Not done or unsure: none
- Reviewer should look at: the git fallback condition (non-zero exit or `OSError`) and the `os.walk` pruning, since that decides whether a non-git folder is actually scanned.

### Review (Claude, after Steps 3-5): DONE
- Step 3 (`run_id`): PASS, diff identical in logic to Claude's reference fix. This run also confirmed the panel live in a fresh session: log stream, header, one toast.
- Step 4 (watchdog): PASS 37/37. Claude fixed two edge cases the tests missed and added a test: a worker that closes its output but keeps running (now stopped after the idle time), and an unbounded `reader.join()` after a kill. Suite 38/38, still ~13 s.
- Step 5 (non-git): PASS 44/44.
- Mod (Claude): the guard now covers only files inside the session's project (it had blocked test files Claude wrote in a scratch folder), skips `tests/`, `__tests__/`, `spec/` and `.delegate/`, and reads `big_edit_lines` from `.delegate/config.json`; the panel prefers the session's own project over `~/.delegate/latest.json`; `timed_out` runs are red and get one toast "stopped (idle|timeout)"; a toast is claimed before any await, so overlapping polls cannot toast twice. First mod tests: `mod/hooks/register.test.tsx`, 9/9 with `claude plugin test mod`.

### Step 6: a diff of every run, and `delegate diff`: DONE
- Changed: `delegate.py`: added `difflib`; `copy_before_files` copies the snapshot's files and tests into `runs/<run_id>/before/` (skipping >1 MB); `build_patch` writes `diff.patch` with unified diffs and `diff_stat`; the verdict gets `diff`/`diff_stat` and the summary prints the diff line.
- Changed: `delegate.py`: added `latest_run_dir` (shared by `perform_check` and the new `cmd_diff`) and the `delegate diff STEP` subcommand.
- Step tests: 10 passed / 0 failed   Full suite: 54 passed / 0 failed
- Not done or unsure: none
- Reviewer should look at: the old-text fallback in `build_patch` (before copy first, then `git show HEAD:<path>` in git mode, else empty) and the UTF-8 binary path, since those decide what the patch compares against.

### Step 7: one-command setup and a version: DONE (report written by Claude)
- Changed: `delegate.py`: `VERSION = "0.2.0"` and `--version`; `init` installs opencode's global rules from `templates/opencode-AGENTS.md` only when missing (`$XDG_CONFIG_HOME` or `~/.config`), `--no-global` skips it; `parse_args` exits are caught so `main` never exits.
- Step tests: 6 passed / 0 failed   Full suite: 60 passed / 0 failed
- Not done or unsure: opencode made every edit in its first 44 seconds, then printed nothing for 10 minutes. The new watchdog stopped it (`timed_out`, `stopped_because: idle`) before it wrote this report. Claude reviewed `delegate diff 7` (first real use of Steps 4 and 6): the patch matches the spec.
- Reviewer should look at: nothing open.

### Step 8: the README for GitHub: DONE (written by Claude)
- opencode could not do this step: the run printed only its header and then nothing for 10 minutes, and the watchdog stopped it (`stopped_because: idle`). `opencode run --print-logs` showed the cause: `Free usage limit reached` (and `Your balance is empty` for the paid fallback). opencode does not exit on this error; it waits forever with no output. Other free models failed the same way.
- Claude wrote `README.md` from the Step 8 spec, keeping every fact of the old README and adding Steps 3-7.
- Full suite: 60 passed / 0 failed. Mod tests: 9/9.
- Follow-up: fail fast on provider errors instead of waiting for the idle limit (FEATURES_PLAN.md, v0.3 item 0).

### Step 9: a fallback model, and fail fast on provider errors: DONE (written by Claude)
- opencode could not do this step: on Nemotron the run printed its header and then nothing for 5 minutes (watchdog: `idle`). `--print-logs` showed `Free usage limit reached` for both free models: the free quota is per account.
- Claude wrote it in small edits: `run_worker()` (one attempt: watchdog plus a provider-error scan of each log line, title-helper errors ignored), `cmd_run` loops over `[model] + fallback_models` and switches only when the failed worker changed no file, new status `provider_error`, `models_tried`, `provider_error` in `current.json`, `--no-fallback`, status lines, `fallback_models` in `init`. README and FEATURES_PLAN updated; version 0.2.1.
- Mod (Claude): `provider_error` runs are red and get one toast naming the error. Mod tests 10/10.
- Step tests: 11 passed / 0 failed   Full suite: 71 passed / 0 failed (~19 s).
- The repo was renamed to claude-opencode (the user's choice); GitHub redirects the old URL.
- Follow-up (Claude, same day): OpenRouter's privacy refusal (`Error: 0 endpoints out of 1 requested ...`, opencode exits 1 at once) is now a provider error too. Detection now trusts only opencode's own lines (`timestamp=... level=ERROR` or a leading `Error: `), because a worker editing `delegate.py` prints these texts in diffs (new test caught that false alarm). Fixed a crash: on macOS `os.killpg` on an exited worker raises `PermissionError`. Suite 73/73. Real run: OpenRouter Nemotron refused, switched to OpenCode Nemotron, quota refused, clean stop in 8.5 s.
- Follow-up 2 (Claude): benchmark of free OpenRouter models on one small step (function + script, 2 tests), same time, no fallback: nemotron-3.5-super-vl 17 s PASS, nemotron-3.5-lightning 22 s PASS, ernie-5.5-flash-preview 26 s PASS, gemma-4-31b-it and gemma-4-26b-a4b-it failed after 72 s ("temporarily rate-limited upstream"). Added `rate-limited` to `PROVIDER_ERRORS` (it did not match `rate limit`) with a test. Suite 74/74 (~20 s, at the budget).
- Names (Claude): the repo, the README, the plan and the marketplace are all `claude-opencode` now; the mod installs as `delegate@claude-opencode`. Earlier entries in this log keep the names that were true when they were written.


### Step 10: bounded auto-retry on mechanical failures: DONE (finished by Claude)
- opencode (OpenRouter Nemotron Ultra) wrote most of `delegate.py` (`DEFAULT_RETRIES`, `RETRY_PROMPT`, `resolve_retries`, `find_session`, `failed_checks`, the suite `tail`, the attempt loop), then OpenRouter refused with `Rate limit exceeded: free-models-per-day` before the README and the report. It had changed files, so no fallback (as designed). Check at that point: 11/19 step tests.
- Claude fixed four bugs in the loop: `current.json` was not written after an attempt was recorded (so `attempts` stayed `[]` on disk); a retry walked the whole fallback chain and added to `models_tried` again (a retry now stays on its model); `log` moved to the new attempt only after it ended (the panel now follows it from the start); attempt 1 took a second snapshot (a passing run paid for it). Also: `attempts:` line in `delegate status`, `find_session` survives JSON that is not a list of objects, README (Settings, Commands, "Auto-retry").
- Design note: the session id comes from `opencode session list --format json` (newest session of this folder, title "Step N", created since the run started), not from `--format json` events, so the log the panel shows stays plain text.
- Step tests: 19 passed / 0 failed   Full suite: 93 passed / 0 failed (22.6 s: over the 20 s budget, which was already at ~20 s before this step).
- Not done or unsure: no real opencode run of a retry yet (the OpenRouter free quota is out for today). Follow-up: bring the suite back under 20 s.

### Step 11: scoped handoff: DONE
- Changed: `delegate.py`: new `step_text` and `attach_args`, `allowed_files` now uses `step_text`, `PROMPT` carries the step text, `--file` pairs added on attempt 1 only. `README.md`: one sentence in "How it works".
- Step tests: 7 passed / 0 failed   Full suite: 100 passed / 0 failed
- Not done or unsure: no real opencode run; `--file` placement after the prompt is only tested with the fake script.
- Reviewer should look at: the retry command (attempt > 1) gets no `--file`; a step with a missing PLAN section gives an empty step text in the prompt.
- Review (Claude): opencode and OpenRouter free quotas were both out, so a Sonnet subagent wrote this step from the spec. Claude checked the diff and confirmed with the real opencode 1.19.3 that `<prompt> --file a --file b --print-logs` parses as one message plus two files, and that opencode refuses to start (`Error: File not found`) on a missing file, which is why missing files are skipped. Not measured yet: turns and time before and after on real steps (needs quota).

### Step 12: `delegate cancel`: DONE
- Changed: `delegate.py`: new `cmd_cancel` and `cancel` subcommand; `run_worker` takes `cancel_path` (one `exists()` per 0.2 s tick, post-close wait is now 0.2 s slices); `cmd_run` deletes stale/own `cancel.json`, never falls back or retries after a cancel, honours `no_check` from the request, status `cancelled`.
- Changed: `README.md`: `delegate cancel [--no-check]` row in the Commands table.
- Step tests: 7 passed / 0 failed   Full suite: 107 passed / 0 failed
- Not done or unsure: README has no list of statuses, so `cancelled` is only in the new row. `current.json` already says `cancelled` before the check ends (cancel returns then).
- Reviewer should look at: the post-close wait loop in `run_worker`, and the `break` after a cancel in the fallback loop of `cmd_run`.
- Review (Claude): written by a Sonnet subagent (free quotas out). Diff matches the spec; a cancel never falls back or retries; the post-close wait now runs in 0.2 s slices with the same limit. Accepted as is: `delegate cancel` returns once the status leaves `running`, which happens before the check ends (the same as `timed_out`). Mod (Claude): `cancelled` runs are red and get one toast `Step N: cancelled`; mod tests 11/11. Full suite 107/107 (25 s, over the 20 s budget: see follow-up in Step 10).

### Step 13: `delegate revert`: DONE
- Changed: `delegate.py`: added `cmd_revert`, helper `remove_empty_parents` and the `revert` subcommand.
- Changed: `README.md`: added a `delegate revert N` row to the Commands table.
- Step tests: 9 passed / 0 failed   Full suite: 116 passed / 0 failed
- Not done or unsure: none
- Reviewer should look at: a missing `before.json` is treated as empty (every path then goes to case 5 and is deleted); a file whose parent path is a file or a symlink is only unlinked, not followed.
- Review (Claude): written by a Sonnet subagent (free quotas out). Claude fixed two edges: a missing `before.json` made every listed path look new, so revert would have deleted them all (now it refuses, returns 2); a path in `check.json` that resolves outside the project is skipped. Both checked by hand in a scratch repo. Version 0.3.0 (v0.3 is complete); `tests/test_setup.py` and the mod's `plugin.json` follow.

### Step 14: tests in any folder: DONE
- Changed: `delegate.py`: `DEFAULT_TEST_GLOBS`, `resolve_test_globs`, `compile_glob` (lru_cache), `glob_match`, `is_test_path`; `snapshot` builds `tests` from one extra `git ls-files -c -o --exclude-standard` (git mode) or from the `walk_files` result (walk mode); `compute_verdict` and `cmd_revert` use `is_test_path`; `init` writes `test_globs`.
- Changed: `README.md`: `test_globs` in Settings (example and one line); "Tests unchanged" row names the default globs.
- Step tests: 13 passed / 0 failed   Full suite: 129 passed / 0 failed (29.8 s)
- Not done or unsure: a `test_globs` value in config that is not a list falls back to the default.
- Reviewer should look at: `compile_glob` (`**/` vs other `**`), and that `snapshot` in git mode counts only existing regular files from `ls-files -c -o`.
- Review (Claude): written by a Sonnet subagent. Diff matches the spec. On this repo a snapshot takes 19 ms and now also protects `mod/hooks/register.test.tsx`. Mod (Claude): the edit-size guard skips paths matching the project's `test_globs` (same defaults and glob rules, ported to TypeScript), keeping its old folder rule; 2 new mod tests, 13/13. Known, not fixed: `git ls-files` quotes non-ASCII paths (an older limit of the `files` map too). Full suite 129/129 in 30 s: over budget, next chore.

### Chore (Claude): the test suite back under 20 s: DONE
- Measured: setUp 35 ms and a full fake run 113 ms per test, so `delegate` itself is lean; the suite was slow because it has 129 tests, and the watchdog tests waited 1-2 s each in real time.
- Watchdog tests: idle 1 s -> 0.5 s, timeouts 2 s / 1.5 s -> 1 s / 0.8 s (same behaviour tested).
- New `tests/parallel.py`: runs each test module in its own process at the same time and prints a unittest-style `Ran N tests` / `OK` summary. 129 tests in 8.5 s (three runs), against 26 s serial. This repo's `.delegate/config.json` uses it as `test_command`; CI keeps the serial `discover`.

### Step 15: globs in "Files you may edit": DONE (written by Claude)
- Changed: `delegate.py`: `is_pattern`, `is_allowed` (exact entry, or `glob_match` for an entry with `*` or `?`); the "outside allowed" check uses it; `attach_args` skips pattern entries. `README.md`: the pattern sentence in "Writing a step".
- About 10 lines, so Claude wrote it directly instead of starting a worker.
- Step tests: 4 passed / 0 failed   Full suite: 133 passed / 0 failed (`tests/parallel.py`)


### Step 16: test runners other than unittest: DONE
- Changed: `delegate.py`: added `detect_test_command`, `parse_suite` (unittest, pytest, jest, vitest, cargo, go), `run_suite` uses it and catches `OSError`; `cmd_init` uses the detected command. `README.md`: one line in Settings.
- Step tests: 17 passed / 0 failed   Full suite: 150 passed / 0 failed
- Not done or unsure: none
- Reviewer should look at: the Go package regex (`^(ok|FAIL)\s+\S`) and that `ran` for pytest counts only passed, failed and error words (not skipped).
- Review (Claude): written by a Sonnet subagent. Claude found and fixed one bug: the Go package regex used `\s+`, which crosses a newline, so a bare `FAIL` line ate the next `ok` line (`0 ok, 2 FAIL` instead of `1 ok, 1 FAIL`); now `[ \t]+`, with a regression test. Detection checked on a real pytest project folder. Not verified against live runner output: pytest, Go and cargo are not installed here, and jest/vitest would need a download; the fixtures follow each runner's documented output.

### Step 17: a pluggable worker: DONE
- Changed: `delegate.py`: `RUNNER_PRESETS`, `resolve_runner`, `cmd_run` builds a template command (`str.replace`, no `--file`/`--print-logs`/`--session`/`find_session`), `"runner"` in `current.json`, bad runner returns 2 before anything starts.
- Changed: `README.md`: new "Other workers" section.
- Step tests: 8 passed / 0 failed   Full suite: 158 passed / 0 failed
- Not done or unsure: `codex` and `gemini` presets were not run for real (tests use fakes). Provider-error detection still reads opencode-style log lines only.
- Reviewer should look at: the runner name logic in `cmd_run` (preset name vs `custom`) and that the opencode argv branch is unchanged.
- Review (Claude): written by a Sonnet subagent. Diff matches the spec; the opencode command is unchanged, and `{prompt}` is replaced last, so braces in a prompt are safe. Presets checked against `codex exec --help` (`-m`, `--sandbox workspace-write`) and `gemini --help` (`-m`, `--approval-mode auto_edit`, `-p`); the real programs were not started (it would spend the user's quota). README: say that `model` and `fallback_models` must be names the chosen worker knows. Provider-error detection still reads opencode's log format only; the `Error: ` prefix rule may catch other tools.

### Step 18: parallel steps in git worktrees: DONE
- Changed: `delegate.py`: `--worktree` flag, `cmd_run_worktree` plus helpers (`worktree_start`, `merge_one`, `worktree_merge`); `cmd_run` delegates first when `args.worktree` is set.
- Changed: `README.md`: new "Parallel steps" section.
- Step tests: 8 passed / 0 failed   Full suite: 166 passed / 0 failed
- Not done or unsure: if the worktree cannot be created, the run returns 2 with the git error; `.delegate/runs` copy uses `dirs_exist_ok`.
- Reviewer should look at: `merge_one` (base fallback to `git show HEAD:<path>`), the lock loop, and that the printed "files" count includes PLAN.md.
- Review (Claude): written by a Sonnet subagent. Claude read the start and merge code in full: the 3-way rules match the spec, nothing is written when any path conflicts, the lock is released in a `finally`, a normal run is untouched. Fixed: a deleted path that is now a folder (a submodule) no longer crashes the start; the merge message counts only the files actually written. Worktree tests 3/3 runs green. README: how to drop a kept worktree.

### Mod (Claude): worktree rows, diff stat, guard pause: DONE
- FEATURES_PLAN items 10 (panel part), 12 and 13, all in `mod/` (Claude's part).
- Panel: one yellow row per step running in a worktree (read with `$.fs.list` from `.delegate/worktrees/*/.delegate/current.json`); under PASS/FAIL the diff stat `+A -R in N files` and up to 6 file names; the end-of-run toast carries the diff stat. The `run` atom's shape is now `run-2` (its value gained fields).
- `/delegate pause` and `/delegate resume`: a session-scoped atom turns the edit-size guard off and on (atoms are per session; nothing carries to other sessions). Not done: the optional per-file line count across several edits.
- Fixed two old TypeScript warnings that `claude plugin validate` reported (glob escape in the guard, the test harness). Mod tests 16/16.


### Step 19: time, turns, tokens and cost: DONE (Sonnet stopped as BLOCKED; Claude finished it)
- Changed: `delegate.py`: `collect_usage`, `start_usage` (daemon thread, started after each worker attempt, joined <= 35 s at the end), `elapsed_seconds` and `usage` in `current.json`, `runs/<id>/usage.json`, `status` lines, `status --all`.
- Changed: `README.md`: `usage.json` and the new `current.json` keys in the `.delegate/` folder, `status --all` row in Commands.
- Step tests: 9 passed / 0 failed   Full suite: 175 run, 6 modules fail (test_allowed_globs, test_cancel, test_cli, test_retry, test_scoped, test_watchdog; about 22 tests)
- Not done or unsure: the old tests cannot pass with the spec: their fake opencode treats every call as a worker run. It overwrites its argv file on each call (so the later `session list` / `export` calls replace the worker's argv that the tests read), `test_retry.test_passing_run_pays_nothing` asserts "no session list ... on a passing run" (3 calls now), and in the cancel and watchdog tests the fake runs its long sleep for `session list`/`export` and the run waits for it (35 s join, tests time out). I did not edit tests/.
- Reviewer should look at: whether the old fakes should answer `session` and `export` quickly and log to a different place (tests/ edit by Claude), and `test_retry` line 145 should expect the export calls.
- Review (Claude): the worker was right to stop. The spec was wrong: usage on every run adds two opencode calls to every run, which breaks Step 10's promise that a passing run pays nothing and every older test fake. Fix (spec changed above): opt-in with `"usage": true`, which `delegate init` writes; the join waits at most 10 s, not 35 s. `elapsed_seconds` is always recorded.
- Real data found a real bug: through a pipe, opencode 1.19.3 cuts `export` at exactly 65,536 bytes, so the JSON never parsed and usage was always `null` on real runs. Now the export goes to a temporary file. The test fake now cuts its output on a pipe the same way; checked that the old pipe code gives `None` against it and the fixed code the right sums. Real Step 10 run: 19 turns, 837,558 tokens (most of them cache reads), $0.
- Mod (Claude): the panel header shows `Step N · status · 1m 23s · 14k tok · $0.00` (a running step counts from its start; over an hour it shows `5h 10m`). Mod tests 18/18.
- Step tests: 11 passed / 0 failed   Full suite: 177 passed / 0 failed (`tests/parallel.py`)

### Release (Claude): v0.5.0
- v0.3, v0.4 and v0.5 of FEATURES_PLAN.md are done (Steps 10-19 plus the mod work). Version 0.5.0 in `delegate.py`, the mod's `plugin.json` and `tests/test_setup.py`.
- Chores: `CONTRIBUTING.md` (written by a Sonnet subagent, checked by Claude), the mod icon (`mod/.claude-plugin/icon.svg`), the CI matrix was already there. CI note: every cancelled macOS job so far was "The job was not acquired by Runner", a GitHub capacity limit; every job that ran passed.
- Not done: the demo GIF (needs a real recorded run, and the free quotas are out today). The Step 11 measurement is done (next item).
- Step 11 measured (Claude, 2026-12-05): two small steps (`slugify`, `truncate_words`) added to a copy of this 898-line `PLAN.md`, each run once by v0.2.1 (the worker reads the whole plan) and once by v0.5.0 (the step text goes in the prompt), with `openrouter/nvidia/nemotron-3.5-super-vl:free` and `--no-fallback`, each in a fresh git copy. Usage read from `opencode export`.

  | Step | Version | Turns | Tokens | Uncached input | Output | Seconds |
  | --- | --- | --- | --- | --- | --- | --- |
  | slugify | v0.2.1 | 10 | 351,382 | 71,494 | 1,423 | 29.5 |
  | slugify | v0.5.0 | 9 | 250,273 | 79,059 | 1,009 | 26.9 |
  | truncate_words | v0.2.1 | 9 | 315,082 | 69,678 | 1,499 | 29.7 |
  | truncate_words | v0.5.0 | 10 | 243,028 | 80,320 | 1,609 | 28.9 |

  Result: total tokens fall 29% and 23% (about a quarter). Turns and time do not change in a way one run can show. The saving is in cached context: the whole plan is no longer read once and then carried in every later turn. All four workers wrote correct code (the step tests and the suite pass); the check said "not passed" only because the measuring script wrote its own log inside the project. Limits: one run per cell, one free model, steps of about 10 lines; on a bigger step the plan is a smaller share of the context.
- Mod (Claude, after the release): the guard counts the code lines written directly to each project file in this session; past `big_edit_total_lines` (default 3 x `big_edit_lines`) the next edit is sent back. The count starts again when a new delegated run starts, and `/delegate pause` turns it off. Mod tests 20/20.
- CI (Claude, after the release): a `mod` job installs Claude Code from npm and runs `claude plugin validate mod` (failing on any `TS` error) and `claude plugin test mod`; neither needs a login (checked locally with an empty home folder). First run: all 9 jobs green.
