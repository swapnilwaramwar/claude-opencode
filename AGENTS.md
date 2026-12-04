# AGENTS.md: project rules for the coding agent (opencode)

The general rules are in your global rules file (`~/.config/opencode/AGENTS.md`): one step at a time, never edit
`tests/`, edit only the files the step lists, no commits, report in the Progress log of `PLAN.md`.

## Commands (run from the project root)
- One test file: `python3 -m unittest tests.test_cli -v`
- Full test suite: `python3 -m unittest discover -s tests` (or `python3 tests/parallel.py`: the same tests, one process per module, ~3x faster)

## Project notes
- `delegate.py` is one file, Python 3.10+, standard library only (no pip installs).
- The tests never call the real opencode: they point `DELEGATE_OPENCODE` at a fake script.
- `mod/` is the Claude Code mod. Claude writes it; do not edit it.
