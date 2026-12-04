# PLAN.md

**Goal:** (one or two sentences: what is true when this plan is done.)

**How this plan runs:** Claude writes each step and its acceptance tests in `tests/`. opencode does one step per run
(`delegate run N`). `delegate check N` and Claude review the result before the next step.

---

## Step 1: (title)

**Why:** (what is wrong or missing, and what happens if nobody does this.)

**Files you may edit:** `path/one.py`, `path/two.py`

**Change:** (exact: function names and signatures, where new code goes, the order of checks.)

**Done when:** (the test file that must pass, and the full suite count.)

**Reviewer checks:** (what Claude looks at beyond the tests.)

---

## Progress log

<!-- opencode adds one report per step here, after the last ### report. -->
