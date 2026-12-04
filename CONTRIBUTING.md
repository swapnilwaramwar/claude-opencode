# Contributing

claude-opencode is a way to split work between models. Claude plans each step. A free model (opencode) writes the code. A referee checks the result with mechanical tests.
The project has two parts. `delegate.py` is one Python file that uses only the standard library. `mod/` is the Claude Code mod.

## Run the tests

- `python3 -m unittest discover -s tests` runs the full Python suite. CI runs this command on Linux and macOS with Python 3.10, 3.11, 3.12 and 3.13.
- `python3 tests/parallel.py` runs the same tests with one process for each test module. It is faster.
- `claude plugin test mod` runs the tests of the mod.
- `claude plugin validate mod` validates the mod.

The tests never call the real opencode. They set `DELEGATE_OPENCODE` to a fake script.

## How a change is made

Each change is a step. A step is a `## Step N:` section in `PLAN.md`.

1. Write the step. Put a `**Files you may edit:**` line in it. List every file in backticks.
2. Write the acceptance tests in `tests/` first. Make sure they fail.
3. Give the step to the worker. The worker does one step for each run.
4. The worker never edits `tests/`. The referee checks this.
5. The worker adds a report to the Progress log in `PLAN.md`.
6. Run the full suite and read the output.

A minimal step:

```markdown
## Step 4: a watchdog for the worker

**Files you may edit:** `delegate.py`

**Change:** start opencode with stdin=DEVNULL. Stop it when it prints nothing for `idle` seconds.

**Done when:** `python3 -m unittest tests.test_watchdog -v` passes, and the full suite passes.
```

An entry with `*` or `?` is a pattern. For example, `src/api/*.ts` allows each `.ts` file directly in `src/api/`.

## Rules

- Use only the Python standard library. Do not add dependencies.
- Keep `delegate.py` as one file. Keep the mod as one module.
- Obey the speed rule. A feature that slows the normal path does not ship.
- A retry or a fallback runs only after a failure. A passing run does not pay for it.
- Obey the budgets: a normal run adds 0.3 s or less of waiting, and the full suite takes 20 s or less.
- A new feature that costs time must be opt-in, or it must act only when something already failed.

## Pull requests

- Keep each pull request small and focused on one change.
- Include the tests for the change.
- Make sure both suites pass: `python3 -m unittest discover -s tests` and `claude plugin test mod`.
- Describe what changed and why.
