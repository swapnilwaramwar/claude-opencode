# FEATURES_PLAN.md: what comes after v0.2

v0.2 made the referee hard to fool: a watchdog for stuck workers, file checks without git, a `diff.patch` of every
run, one-command setup, and tests for the Claude Code mod. This file lists the next features, in the order we plan
to build them. Each one becomes a `## Step N:` in `PLAN.md` with failing tests first, like every step so far.

Ideas came from an outside review of similar tools (Claude-to-opencode skills, multi-agent relays, model routers,
Aider's architect/editor mode). The issue numbers that review cited are not verified, so this plan does not
quote them. Verify a claim before it goes into the README.

---

## The speed rule (applies to every feature)

claude-opencode exists to save time and tokens. A feature that slows the normal path does not ship.

| Budget | Limit | How we measure it |
|---|---|---|
| Waiting added to a normal run (worker exits by itself) | 0.3 s or less | `test_normal_run_is_not_slowed_down` (fake worker, `--no-check`) |
| `delegate check` overhead, test suite excluded | 0.5 s or less on this repo | time `delegate check` with `test_command` set to `true` |
| Snapshot of a git repo with 10,000 files | 0.5 s or less | `git ls-files` only lists changed files, so keep it that way |
| Full test suite of this repo | 20 s or less | `python3 tests/parallel.py` (8.5 s at 129 tests; serial `discover` took 26 s) |
| New features that cost time | opt-in, or they act only when something already failed | the review of each step |

Rules that follow from it:
- Retries and fallbacks run **only after a failure**. A passing run never pays for them.
- Nothing polls faster than the watchdog (0.2 s), and nothing reads whole files when a tail will do.
- No new dependencies: `delegate.py` stays one standard-library file, the mod stays one module.

---

## v0.3: fewer Claude turns per step

### 0. Fail fast on provider errors: DONE in v0.2.1 (Step 9)
- **Why:** when the free quota runs out, opencode prints `Free usage limit reached` only to its debug log, prints
  nothing on its normal output, and **never exits**. The v0.2 watchdog catches it, but only after `idle_seconds`
  (10 minutes). Two v0.2 steps lost 10 minutes each this way.
- **What:** start opencode with `--print-logs --log-level ERROR` and read its stderr apart from its output. On a
  line with `stream error` and a known fatal message (`Free usage limit reached`, `Your balance is empty`,
  `Invalid credential`, `rate limit`), stop the worker at once: `stopped_because: "provider_error"`, the message
  in `current.json`, and a clear line in the panel and the toast. With a fallback chain (item 2), move to the next
  model instead.
- **Speed:** turns a 10-minute stall into about one second. Nothing changes on a working run.
- **Tests:** a fake worker that writes the quota error to stderr and then sleeps: the run stops within 2 seconds
  with `provider_error`; a fake that writes a harmless warning to stderr keeps running.

### 1. Bounded auto-retry on mechanical failures (`--retries N`): DONE in Step 10 (session found with `opencode session list`, not `--format json`)
- **Why:** the most expensive moment is when Claude spends a turn to say "you forgot the report" or
  "one test failed with KeyError". The cheap model can fix that itself.
- **What:** after a check fails, retry **only** when the anti-cheat checks passed (`tests_unchanged` and no
  `outside_allowed`) and the failure is the suite or the missing report. Continue the same opencode session with
  `opencode run --session <id>` (never `--continue`, which picks the last session of any project). Get the
  session id from `--format json` events. The retry prompt holds only the failing check lines and the last 40
  lines of the test output. Every attempt keeps its own log, `before/` and `check.json`
  (`runs/<run_id>/attempt-2/`).
- **Speed:** zero on a passing run. Default `retries: 0` in v0.3. Switch the default to 1 when the logs show it helps.
- **Tests:** a fake worker that fails the suite once and then fixes it; a fake that edits a test (no retry); a
  retry cap; the session id is passed through.

### 2. Model fallback chain: DONE in v0.2.1 (Step 9, default fallback `opencode/nemotron-3.5-super-vl-free`)
- **Why:** free models fail on turn 0 with "rate limit", "Your balance is empty" or "Invalid credential".
- **What:** `"fallback_models": [...]` in `config.json`. When opencode exits non-zero **and changed no files**
  and its log matches a known provider error, start again at once with the next model. `current.json` records
  every model tried.
- **Speed:** zero on a working model. It saves the time a person needs to notice and restart.
- **Tests:** a fake that fails for model A and works for model B; no fallback when files changed.

### 3. Scoped handoff: send the step, not the whole plan: DONE in Step 11
- **Why:** cheap models spend several turns reading a long `PLAN.md` full of finished steps.
- **What:** put the text of `## Step N` in the prompt itself, and attach the files the step lists with
  `opencode run --file <path>` (missing files are skipped). The worker still appends its report to `PLAN.md`.
- **Speed:** makes runs faster. Measure turns and time on three real steps before and after.
- **Measured (2026-12-05):** two small steps on a copy of the 898-line `PLAN.md`, one free model, one run each:
  total tokens fell 29% and 23%; turns (10→9, 9→10) and time (about 28 s) did not change. Details in `PLAN.md`,
  Release v0.5.0.
- **Tests:** the prompt holds the step text and not the other steps; `--file` arguments match the allowed list.

### 4. `delegate cancel`: DONE in Step 12
- **What:** stop the running worker of this project (the process group from `current.json`), status
  `cancelled`, still write the log and run the check unless `--no-check`. The panel shows it in red.
- **Tests:** cancel a sleeping fake; cancel with no run returns 2.

### 5. `delegate revert STEP`: DONE in Step 13
- **Why:** when a worker goes off the rails, undoing its edits by hand without losing Claude's own uncommitted
  tests and plan is error-prone.
- **What:** use what v0.2 already stores: `before/` copies of the files that were changed before the run, and
  `git show HEAD:<path>` for files that were clean. Restore every path in the last `changed_files`, delete files
  the worker added, and never touch `PLAN.md` or `tests/`. Print what it restored. Refuse while a run is going.
- **Tests:** a worker edit, a new file and a pre-run Claude edit all come back exactly; tests stay as they are.

---

## v0.4: any language, any project

### 6. Tests in any folder (`test_globs`): DONE in Step 14
- **What:** `"test_globs"` in `config.json`, default `["tests/**", "test/**", "**/__tests__/**",
  "**/*_test.go", "**/*.spec.*", "**/*.test.*", "**/test_*.py"]`. The tests snapshot hashes every match.
  The "outside allowed" check skips them. The mod guard reads the same list.
- **Speed:** in git repos list the files with one `git ls-files` call plus a filter, not a walk.

### 7. Globs in "Files you may edit": DONE in Step 15
- **What:** a backticked entry with `*` or `?` matches with `fnmatch` (for example `src/api/*.ts`).
  Exact names work as now.

### 8. Test runners other than unittest: DONE in Step 16
- **What:** `delegate init` picks the test command from what it finds (`pyproject.toml` with pytest,
  `package.json` with a test script, `go.mod`, `Cargo.toml`, else unittest). The suite line understands
  pytest, jest/vitest, `go test` and `cargo test` counts. The exit code stays the source of truth.

### 9. Pluggable worker (`runner`): DONE in Step 17 (presets: codex, gemini)
- **Why:** people rotate between opencode, `codex exec`, `gemini` and `aider` as free tiers change.
- **What:** `"runner"` in `config.json`: a preset name (`opencode`, the default, needs no setting) or an argv
  template with `{model}`, `{title}` and `{prompt}`. The checks do not change: they never trusted the worker.
- **Tests:** a custom template runs the fake; presets build the expected argv.

### 10. Parallel steps in git worktrees (`--worktree`): DONE in Step 18 (panel rows: mod)
- **What:** run independent steps at the same time, each in its own `git worktree`. Bring a step's patch back
  only when its check passes. One panel row per running step.
- **Speed:** the main win of v0.4: two or three steps at the same time.

---

## v0.5: proof that it saves money

### 11. Telemetry in the panel: DONE in Step 19 (opt-in `"usage": true`; from `opencode export`, not `--format json`)
- **What:** with `--format json`, record elapsed time, tokens and cost in `current.json`. The panel header shows
  `Step 4 · running · 38s · 14k tok · $0.00`. `delegate status` prints the totals per step.

### 12. Guard escape hatch: DONE (mod, with the per-file line count: `big_edit_total_lines`)
- **What:** `/delegate pause` turns the edit-size guard off for this session (for generated files, migrations
  or schemas), and `/delegate resume` turns it back on. Optional: count lines per file across several edits, so
  splitting one big change into small edits does not get around it.

### 13. Diff stat in the panel: DONE (mod)
- **What:** under the PASS/FAIL line, show `+A -R in N files` and the names of the changed files.

---

## Open-source chores (any time)
- GitHub Actions: DONE (Python 3.10-3.13, Linux and macOS). macOS jobs are sometimes cancelled when GitHub has no runner free.
- A demo GIF of a full run (panel, toast, `delegate diff`) at the top of the README: DONE as `docs/demo.gif`
  (a real run with a free model, recorded from the Claude window only).
- A square icon for the mod: DONE as `mod/.claude-plugin/icon.svg` (the validator accepts SVG).
- `CONTRIBUTING.md`: DONE.
- Type-check the mod in CI: DONE another way. The `mod` CI job runs `claude plugin validate mod` (it type-checks;
  the job fails on any `TS` error, which validate reports as a warning) and `claude plugin test mod`. `tsc -p mod`
  itself cannot run in CI: the mod's tsconfig extends types Claude Code writes when it loads the mod.
