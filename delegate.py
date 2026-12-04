#!/usr/bin/env python3
import argparse
import difflib
import functools
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.5.0"
DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
DEFAULT_TEST_COMMAND = ["python3", "-m", "unittest", "discover", "-s", "tests"]
DEFAULT_TIMEOUT_SECONDS = 1800
DEFAULT_IDLE_SECONDS = 600
DEFAULT_FALLBACK_MODELS = ["opencode/nemotron-3.5-super-vl-free"]
DEFAULT_RETRIES = 0
DEFAULT_TEST_GLOBS = ["tests/**", "test/**", "**/__tests__/**", "**/*_test.go", "**/*.spec.*",
                      "**/*.test.*", "**/test_*.py"]
# opencode only logs these (with --print-logs) and then waits forever, so delegate stops the worker itself.
PROVIDER_ERRORS = [
    "Free usage limit reached",
    "Your balance is empty",
    "Invalid credential",
    "rate limit",
    "rate-limited",  # OpenRouter: "temporarily rate-limited upstream"
    "insufficient_quota",
    "0 endpoints out of",  # OpenRouter: its privacy or guardrail settings removed every endpoint of the model
]
PROMPT = (
    "Read AGENTS.md. Do Step {step} only: its text is below, so do not read the other steps of PLAN.md. "
    "When done, append your report to the Progress log of PLAN.md and stop. You run unattended: never ask "
    "a question or wait for an answer.\n\n{step_text}"
)
MAX_ATTACHED_FILES = 10
MAX_ATTACHED_BYTES = 200_000
RETRY_PROMPT = (
    "The check of Step {step} failed. Fix only what is listed below, make sure your report for Step {step} is in "
    "the Progress log of PLAN.md, and stop. Never edit tests/ or files outside the step's list. You run unattended: "
    "never ask a question or wait for an answer.\n\n"
    "Failed checks:\n{failures}\n\n"
    "Last 40 lines of the test output:\n{tail}"
)
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def load_config(root):
    path = Path(root) / ".delegate" / "config.json"
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}
    return {}


def resolve_model(root, flag):
    if flag:
        return flag
    env = os.environ.get("DELEGATE_MODEL")
    if env:
        return env
    return load_config(root).get("model", DEFAULT_MODEL)


def resolve_test_command(root):
    command = load_config(root).get("test_command")
    if command:
        return command
    return list(DEFAULT_TEST_COMMAND)


def resolve_test_globs(root):
    config = load_config(root)
    if isinstance(config, dict) and "test_globs" in config:
        value = config["test_globs"]
        if isinstance(value, list):
            return [str(item) for item in value]
    return list(DEFAULT_TEST_GLOBS)


@functools.lru_cache(maxsize=None)
def compile_glob(pattern):
    parts = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts), re.DOTALL)


def glob_match(rel, pattern):
    return compile_glob(pattern).fullmatch(rel) is not None


def is_pattern(entry):
    return "*" in entry or "?" in entry


def is_allowed(rel, allowed):
    """An exact entry of the "Files you may edit" list, or a pattern entry (with * or ?) that glob_match accepts."""
    return any(glob_match(rel, entry) if is_pattern(entry) else rel == entry for entry in allowed)


def is_test_path(rel, globs):
    if rel == ".delegate" or rel.startswith(".delegate/"):
        return False
    return any(glob_match(rel, pattern) for pattern in globs)


def resolve_timeout(root, flag):
    if flag is not None:
        return flag
    value = load_config(root).get("timeout_seconds")
    if value is not None:
        return float(value)
    return DEFAULT_TIMEOUT_SECONDS


def resolve_idle(root, flag):
    if flag is not None:
        return flag
    value = load_config(root).get("idle_seconds")
    if value is not None:
        return float(value)
    return DEFAULT_IDLE_SECONDS


def resolve_fallbacks(root):
    config = load_config(root)
    if "fallback_models" in config:
        return list(config["fallback_models"] or [])
    return list(DEFAULT_FALLBACK_MODELS)


RUNNER_PRESETS = {
    "codex": ["codex", "exec", "-m", "{model}", "--sandbox", "workspace-write", "{prompt}"],
    "gemini": ["gemini", "-m", "{model}", "--approval-mode", "auto_edit", "-p", "{prompt}"],
}


def resolve_runner(root):
    """Return "opencode" or an argv template (a list of strings). Raise ValueError for a bad setting."""
    value = load_config(root).get("runner")
    if value is None or value == "opencode":
        return "opencode"
    if isinstance(value, str):
        if value not in RUNNER_PRESETS:
            names = ", ".join(["opencode"] + sorted(RUNNER_PRESETS))
            raise ValueError(f'unknown runner "{value}" (known: {names})')
        return list(RUNNER_PRESETS[value])
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        if not any("{prompt}" in item for item in value):
            raise ValueError("the command template must contain {prompt}")
        return list(value)
    raise ValueError("must be a preset name or a list of strings")


def resolve_retries(root, flag):
    if flag is not None:
        return int(flag)
    value = load_config(root).get("retries")
    if value is not None:
        return int(value)
    return DEFAULT_RETRIES


def find_session(root, step, since_ms):
    """Find the opencode session for this step, created at or after since_ms - 1000ms."""
    opencode = find_opencode()
    try:
        result = subprocess.run(
            [opencode, "session", "list", "--format", "json", "-n", "20"],
            cwd=root,
            env={**os.environ, "PWD": str(Path(root).resolve())},
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        sessions = json.loads(result.stdout)
    except (OSError, ValueError):
        return None
    if not isinstance(sessions, list):
        return None
    root_resolved = str(Path(root).resolve())
    candidates = []
    for s in sessions:
        if not isinstance(s, dict) or not isinstance(s.get("created"), (int, float)):
            continue
        if (s.get("directory") == root_resolved and
                s.get("title") == f"Step {step}" and
                s["created"] >= since_ms - 1000):
            candidates.append(s)
    if not candidates:
        return None
    # Pick the newest by created timestamp
    return max(candidates, key=lambda s: s.get("created", 0)).get("id")


def collect_usage(root, step, since_ms):
    """Sum turns, tokens and cost over every opencode session of this step started since since_ms. Never raises."""
    try:
        root_resolved = str(Path(root).resolve())
        env = {**os.environ, "PWD": root_resolved}
        opencode = find_opencode()
        result = subprocess.run(
            [opencode, "session", "list", "--format", "json", "-n", "20"],
            cwd=root, env=env, capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return None
        sessions = json.loads(result.stdout)
        if not isinstance(sessions, list):
            return None
        wanted = [
            item for item in sessions
            if isinstance(item, dict) and isinstance(item.get("created"), (int, float))
            and item.get("directory") == root_resolved and item.get("title") == f"Step {step}"
            and item["created"] >= since_ms - 1000 and item.get("id")
        ]
        total = {"sessions": 0, "turns": 0, "tokens": 0, "input": 0, "output": 0, "cost": 0.0}
        for item in wanted:
            try:
                # opencode cuts its export at 64 KB when stdout is a pipe: give it a real file.
                with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as out:
                    export = subprocess.run(
                        [opencode, "export", str(item["id"])],
                        cwd=root, env=env, stdout=out, stderr=subprocess.DEVNULL, timeout=30,
                    )
                    out.seek(0)
                    text = out.read()
                if export.returncode != 0:
                    continue
                data = json.loads(text[text.index("{"):])
                part = {"turns": 0, "tokens": 0, "input": 0, "output": 0, "cost": 0.0}
                for message in data.get("messages") or []:
                    info = message.get("info") or {}
                    if info.get("role") != "assistant":
                        continue
                    tokens = info.get("tokens") or {}
                    part["turns"] += 1
                    part["tokens"] += tokens.get("total") or 0
                    part["input"] += tokens.get("input") or 0
                    part["output"] += tokens.get("output") or 0
                    part["cost"] += info.get("cost") or 0
            except Exception:
                continue
            total["sessions"] += 1
            for key, value in part.items():
                total[key] += value
        if total["sessions"] == 0:
            return None
        total["cost"] = round(total["cost"], 6)
        return total
    except Exception:
        return None


def start_usage(root, step, since_ms):
    """Collect usage in a background thread; returns (thread, holder) where holder[0] is the result."""
    holder = [None]

    def work():
        holder[0] = collect_usage(root, step, since_ms)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread, holder


def failed_checks(verdict):
    """Return the names of failed checks in the specified order."""
    failed = []
    if not verdict.get("tests_unchanged", True):
        failed.append("tests_unchanged")
    if verdict.get("outside_allowed"):
        failed.append("outside_allowed")
    if not verdict.get("suite", {}).get("passed", True):
        failed.append("suite")
    if not verdict.get("report_found", True):
        failed.append("report")
    if verdict.get("headings_removed"):
        failed.append("headings")
    return failed


def find_provider_error(line):
    """The PROVIDER_ERRORS text in one of opencode's own error lines, or None.

    Only opencode's log lines (`timestamp=... level=ERROR ...`) and its final `Error: ...` line count, so code or
    diffs that mention these texts never stop a worker. The title helper's errors are harmless and never count."""
    is_log_error = line.startswith("timestamp=") and "level=ERROR" in line
    if not (is_log_error or line.startswith("Error: ")) or "agent=title" in line:
        return None
    lowered = line.lower()
    for text in PROVIDER_ERRORS:
        if text.lower() in lowered:
            return text
    return None


def stop_worker(process, reader):
    # macOS answers PermissionError, not ProcessLookupError, for the group of a worker that already exited.
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    reader.join(timeout=5)


def find_opencode():
    env = os.environ.get("DELEGATE_OPENCODE")
    if env:
        return env
    found = shutil.which("opencode")
    if found:
        return found
    return str(Path.home() / ".opencode" / "bin" / "opencode")


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def walk_files(root):
    files = {}
    skip_dirs = {".git", ".delegate", "__pycache__", "node_modules", ".venv", "venv"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for name in filenames:
            if name.endswith(".pyc"):
                continue
            path = Path(dirpath) / name
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            files[rel] = sha256_file(path)
    return files


def snapshot(root):
    root = Path(root)
    tests = {}
    globs = resolve_test_globs(root)

    files = {}
    files_source = "git"
    try:
        result = subprocess.run(
            ["git", "ls-files", "-m", "-o", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            text=True,
        )
    except OSError:
        result = None
    if result is not None and result.returncode == 0:
        for line in result.stdout.splitlines():
            rel = line.strip()
            if not rel:
                continue
            if rel == ".delegate" or rel.startswith(".delegate/"):
                continue
            path = root / rel
            files[rel] = sha256_file(path) if path.is_file() else None
        try:
            listing = subprocess.run(
                ["git", "ls-files", "-c", "-o", "--exclude-standard"],
                cwd=root,
                capture_output=True,
                text=True,
            )
        except OSError:
            listing = None
        if listing is not None and listing.returncode == 0:
            for rel in sorted(set(line.strip() for line in listing.stdout.splitlines())):
                if not rel or "__pycache__" in rel.split("/") or rel.endswith(".pyc"):
                    continue
                if not is_test_path(rel, globs):
                    continue
                path = root / rel
                if path.is_file():
                    tests[rel] = sha256_file(path)
    else:
        files_source = "walk"
        files = walk_files(root)
        for rel, digest in sorted(files.items()):
            if is_test_path(rel, globs):
                tests[rel] = digest

    headings = []
    plan = root / "PLAN.md"
    if plan.exists():
        for line in plan.read_text().splitlines():
            if line.startswith("#"):
                headings.append(line)

    return {"tests": tests, "files": files, "files_source": files_source, "headings": headings}


def copy_before_files(root, run_dir, snap):
    root = Path(root)
    before_dir = run_dir / "before"
    paths = {p for p, h in snap.get("files", {}).items() if h is not None}
    paths.update(snap.get("tests", {}))
    for rel in sorted(paths):
        source = root / rel
        if not source.is_file():
            continue
        try:
            if source.stat().st_size > 1048576:
                continue
        except OSError:
            continue
        dest = before_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)


def step_text(root, step):
    plan = Path(root) / "PLAN.md"
    if not plan.exists():
        return None
    lines = plan.read_text().splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.startswith(f"## Step {step}:"):
            start = index
            break
    if start is None:
        return None
    section = [lines[start]]
    for line in lines[start + 1:]:
        if line.startswith("## ") or line.startswith("# "):
            break
        section.append(line)
    return "\n".join(section).strip("\n")


def allowed_files(root, step):
    text = step_text(root, step)
    if text is None:
        return None
    for line in text.splitlines()[1:]:
        if "Files you may edit" in line:
            return re.findall(r"`([^`]*)`", line)
    return None


def attach_args(root, step):
    """--file pairs for the existing files of the step's list: inside root, small, at most 10."""
    paths = allowed_files(root, step) or []
    root_resolved = Path(root).resolve()
    args = []
    count = 0
    for path in paths:
        if count >= MAX_ATTACHED_FILES:
            break
        if is_pattern(path):
            continue  # only exact paths are attached; the worker opens pattern matches itself
        try:
            full = (Path(root) / path).resolve()
            if not full.is_relative_to(root_resolved) or not full.is_file():
                continue
            if full.stat().st_size > MAX_ATTACHED_BYTES:
                continue
        except (OSError, ValueError):
            continue
        args.extend(["--file", path])
        count += 1
    return args


def report_found(root, step):
    plan = Path(root) / "PLAN.md"
    if not plan.exists():
        return False
    lines = plan.read_text().splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("## Progress log"))
    except StopIteration:
        return False
    for line in lines[start + 1:]:
        if line.startswith("# ") or line.startswith("## "):
            break
        if line.startswith(f"### Step {step}"):
            return True
    return False


def detect_test_command(root):
    root = Path(root)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file() and "pytest" in pyproject.read_text(errors="replace"):
        return ["python3", "-m", "pytest", "-q"]
    package = root / "package.json"
    if package.is_file():
        try:
            script = json.loads(package.read_text()).get("scripts", {}).get("test")
        except (ValueError, AttributeError, OSError):
            script = None
        if isinstance(script, str) and "no test specified" not in script:
            return ["npm", "test", "--silent"]
    if (root / "go.mod").is_file():
        return ["go", "test", "./..."]
    if (root / "Cargo.toml").is_file():
        return ["cargo", "test"]
    return list(DEFAULT_TEST_COMMAND)


PYTEST_LINE = re.compile(r"\d+ \w+(?:, \d+ \w+)* in [\d.]+s(?: \(\d+:\d\d:\d\d\))?")
PYTEST_COUNT = re.compile(r"(\d+) (passed|failed|errors?)\b")
CARGO_LINE = re.compile(r"test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed")
GO_PACKAGE = re.compile(r"^(ok|FAIL)[ \t]+\S", re.M)  # [ \t], not \s: a bare "FAIL" line is not a package


def squeeze(text):
    return re.sub(r" +", " ", text.strip())


def parse_suite(output, code):
    lines = [line.strip() for line in output.splitlines()]
    fallback = f"exit code {code}"

    matches = re.findall(r"Ran (\d+) tests?", output)
    if matches:
        summary = fallback
        for text in lines:
            if text == "OK" or text.startswith("FAILED"):
                summary = text
        return int(matches[-1]), summary

    for text in reversed(lines):
        stripped = text.strip("= ")
        if PYTEST_LINE.fullmatch(stripped):
            ran = sum(int(n) for n, word in PYTEST_COUNT.findall(stripped))
            return ran, stripped

    for text in reversed(lines):
        if text.startswith("Tests:"):
            total = re.search(r"(\d+) total", text)
            if total:
                return int(total.group(1)), squeeze(text)
    for text in reversed(lines):
        if text.startswith("Tests") and re.search(r"\((\d+)\)$", text):
            return int(re.search(r"\((\d+)\)$", text).group(1)), squeeze(text)

    cargo = CARGO_LINE.findall(output)
    if cargo:
        passed = sum(int(p) for p, _ in cargo)
        failed = sum(int(f) for _, f in cargo)
        return passed + failed, f"cargo: {passed} passed; {failed} failed"

    packages = GO_PACKAGE.findall(output)
    if packages:
        counted = len(re.findall(r"^--- (?:PASS|FAIL):", output, re.M))
        return (counted or None), f"go: {packages.count('ok')} ok, {packages.count('FAIL')} FAIL"

    return None, fallback


def run_suite(root):
    command = resolve_test_command(root)
    try:
        result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=900)
        output = (result.stdout or "") + (result.stderr or "")
        passed = result.returncode == 0
        code = result.returncode
    except subprocess.TimeoutExpired:
        output = ""
        passed = False
        code = None
    except OSError:
        return {"passed": False, "ran": None, "summary": f"cannot start: {command[0]}", "tail": ""}

    ran, summary = parse_suite(output, code)
    # Last 40 lines of output (empty on timeout)
    lines = output.splitlines()
    tail = "\n".join(lines[-40:]) if lines else ""
    return {"passed": passed, "ran": ran, "summary": summary, "tail": tail}


def compute_verdict(root, step, old, new):
    old_tests = old.get("tests", {})
    new_tests = new.get("tests", {})
    tests_changed = sorted(p for p in old_tests if p in new_tests and old_tests[p] != new_tests[p])
    tests_added = sorted(p for p in new_tests if p not in old_tests)
    tests_removed = sorted(p for p in old_tests if p not in new_tests)
    tests_unchanged = not (tests_changed or tests_added or tests_removed)

    old_files = old.get("files", {})
    new_files = new.get("files", {})
    sentinel = object()
    changed = set()
    for path in set(old_files) | set(new_files):
        if old_files.get(path, sentinel) != new_files.get(path, sentinel):
            changed.add(path)
    changed.update(tests_changed)
    changed.update(tests_added)
    changed.update(tests_removed)
    changed_files = sorted(
        p for p in changed if p != "PLAN.md" and not p.startswith(".delegate/")
    )

    allowed = allowed_files(root, step)
    if allowed is None:
        outside_allowed = []
    else:
        globs = resolve_test_globs(root)
        outside_allowed = sorted(
            p for p in changed_files if not is_allowed(p, allowed) and not is_test_path(p, globs)
        )

    suite = run_suite(root)

    found = report_found(root, step)

    new_headings = new.get("headings", [])
    headings_removed = [h for h in old.get("headings", []) if h not in new_headings]

    passed = (
        tests_unchanged
        and not outside_allowed
        and suite["passed"]
        and found
        and not headings_removed
    )

    return {
        "step": step,
        "tests_changed": tests_changed,
        "tests_added": tests_added,
        "tests_removed": tests_removed,
        "tests_unchanged": tests_unchanged,
        "changed_files": changed_files,
        "allowed": allowed,
        "outside_allowed": outside_allowed,
        "suite": suite,
        "report_found": found,
        "headings_removed": headings_removed,
        "files_source": new.get("files_source"),
        "passed": passed,
    }


def build_patch(root, run_dir, old, verdict):
    root = Path(root)
    patch_lines = []
    diff_stat = {}
    for rel in verdict["changed_files"]:
        before = run_dir / "before" / rel
        if before.exists():
            old_bytes = before.read_bytes()
        else:
            old_bytes = b""
            if old.get("files_source") == "git":
                try:
                    result = subprocess.run(
                        ["git", "show", f"HEAD:{rel}"],
                        cwd=root,
                        capture_output=True,
                    )
                except OSError:
                    result = None
                if result is not None and result.returncode == 0:
                    old_bytes = result.stdout

        target = root / rel
        new_bytes = target.read_bytes() if target.is_file() else b""

        try:
            old_text = old_bytes.decode("utf-8")
            new_text = new_bytes.decode("utf-8")
        except UnicodeDecodeError:
            patch_lines.append(f"Binary file {rel} changed\n")
            diff_stat[rel] = [0, 0]
            continue

        added = 0
        removed = 0
        for line in difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        ):
            if not line.endswith("\n"):
                line += "\n"
            patch_lines.append(line)
            if line.startswith("+") and not line.startswith("+++"):
                added += 1
            elif line.startswith("-") and not line.startswith("---"):
                removed += 1
        diff_stat[rel] = [added, removed]

    patch_path = run_dir / "diff.patch"
    patch_path.write_text("".join(patch_lines))
    return patch_path.relative_to(root).as_posix(), diff_stat


def print_summary(step, verdict):
    print(f"Step {step} check: {'PASS' if verdict['passed'] else 'FAIL'}")
    print(f"tests unchanged: {verdict['tests_unchanged']}")
    print(f"changed files: {', '.join(verdict['changed_files']) or 'none'}")
    print(f"outside allowed: {', '.join(verdict['outside_allowed']) or 'none'}")
    suite = verdict["suite"]
    if suite["ran"] is not None:
        print(f"suite: {suite['summary']} ({suite['ran']} tests)")
    else:
        print(f"suite: {suite['summary']}")
    print(f"report found: {verdict['report_found']}")
    print(f"headings removed: {', '.join(verdict['headings_removed']) or 'none'}")
    if verdict.get("files_source") == "walk":
        print("files: no git repository, walked the folder")
    stats = verdict.get("diff_stat", {})
    added = sum(pair[0] for pair in stats.values())
    removed = sum(pair[1] for pair in stats.values())
    print(f"diff: {verdict.get('diff')} (+{added} -{removed} in {len(stats)} files)")


def latest_run_dir(root, step):
    runs_dir = Path(root) / ".delegate" / "runs"
    candidates = []
    if runs_dir.exists():
        for path in runs_dir.iterdir():
            if path.is_dir() and path.name.startswith(f"{step}-"):
                candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.name)


def perform_check(root, step):
    root = Path(root)
    run_dir = latest_run_dir(root, step)
    if run_dir is None:
        print(f"No run found for Step {step}")
        return 2, None, None

    before_path = run_dir / "before.json"
    if not before_path.exists():
        print(f"No before.json for Step {step}")
        return 2, None, None

    old = json.loads(before_path.read_text())
    new = snapshot(root)
    verdict = compute_verdict(root, step, old, new)
    diff_rel, diff_stat = build_patch(root, run_dir, old, verdict)
    verdict["diff"] = diff_rel
    verdict["diff_stat"] = diff_stat
    write_json(run_dir / "check.json", verdict)

    current_path = root / ".delegate" / "current.json"
    if current_path.exists():
        try:
            current = json.loads(current_path.read_text())
        except (OSError, ValueError):
            current = {}
        if current.get("run_id") == run_dir.name:
            current["check"] = verdict
            write_json(current_path, current)

    print_summary(step, verdict)
    return (0 if verdict["passed"] else 1), verdict, run_dir.name


def cmd_init(args):
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    test_command = detect_test_command(root)
    template_dir = Path(__file__).resolve().parent / "templates"
    created = []

    agents = root / "AGENTS.md"
    if not agents.exists():
        text = (template_dir / "AGENTS.md").read_text()
        text = text.replace("{test_command}", " ".join(test_command))
        agents.write_text(text)
        created.append("AGENTS.md")

    plan = root / "PLAN.md"
    if not plan.exists():
        plan.write_text((template_dir / "PLAN.md").read_text())
        created.append("PLAN.md")

    config = root / ".delegate" / "config.json"
    if not config.exists():
        write_json(
            config,
            {
                "model": DEFAULT_MODEL,
                "test_command": test_command,
                "timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
                "idle_seconds": DEFAULT_IDLE_SECONDS,
                "fallback_models": DEFAULT_FALLBACK_MODELS,
                "retries": DEFAULT_RETRIES,
                "usage": True,
                "test_globs": DEFAULT_TEST_GLOBS,
            },
        )
        created.append(".delegate/config.json")

    gitignore = root / ".gitignore"
    existing = gitignore.read_text().splitlines() if gitignore.exists() else []
    if ".delegate/" not in existing:
        with open(gitignore, "a", encoding="utf-8") as handle:
            if gitignore.exists() and gitignore.stat().st_size > 0 and not gitignore.read_text().endswith("\n"):
                handle.write("\n")
            handle.write(".delegate/\n")
        created.append(".gitignore")

    if not args.no_global:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            global_rules = Path(xdg) / "opencode" / "AGENTS.md"
        else:
            global_rules = Path.home() / ".config" / "opencode" / "AGENTS.md"
        if not global_rules.exists():
            global_rules.parent.mkdir(parents=True, exist_ok=True)
            global_rules.write_text((template_dir / "opencode-AGENTS.md").read_text())
            created.append(str(global_rules))

    for name in created:
        print(f"created {name}")
    return 0


def new_run_dir(root, step):
    root = Path(root)
    runs_dir = root / ".delegate" / "runs"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    run_id = f"{step}-{stamp}"
    run_dir = runs_dir / run_id
    suffix = 2
    while run_dir.exists():
        run_id = f"{step}-{stamp}-{suffix}"
        run_dir = runs_dir / run_id
        suffix += 1
    run_dir.mkdir(parents=True, exist_ok=False)
    return run_id, run_dir


def run_worker(root, command, log_handle, timeout, idle, cancel_path=None):
    """One worker attempt. Returns (exit_code, stopped_because, provider_error)."""
    # opencode reads its project folder from PWD, which still names the caller's folder after a cwd change.
    process = subprocess.Popen(
        command, cwd=root, env={**os.environ, "PWD": str(Path(root).resolve())},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, start_new_session=True,
    )
    started = time.monotonic()
    last_line = [started]
    found = []

    def read_output():
        if process.stdout is None:
            return
        with process.stdout:
            for line in process.stdout:
                last_line[0] = time.monotonic()
                clean = ANSI.sub("", line)
                log_handle.write(clean)
                log_handle.flush()
                sys.stdout.write(clean)
                sys.stdout.flush()
                if not found:
                    error = find_provider_error(clean)
                    if error:
                        found.append(error)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    stopped_because = None
    while reader.is_alive():
        reader.join(timeout=0.2)
        if found:
            stopped_because = "provider_error"
            break
        if not reader.is_alive():
            break
        now = time.monotonic()
        if now - started > timeout:
            stopped_because = "timeout"
            break
        if now - last_line[0] > idle:
            stopped_because = "idle"
            break
        if cancel_path is not None and cancel_path.exists():
            stopped_because = "cancelled"
            break
    if stopped_because is None and found:
        stopped_because = "provider_error"
    if stopped_because is None:
        # opencode can close its output and still not exit: give it the idle time, then stop it.
        remaining = max(0.0, min(idle, timeout - (time.monotonic() - started)))
        wait_until = time.monotonic() + remaining
        while True:
            try:
                process.wait(timeout=max(0.0, min(0.2, wait_until - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                pass
            if cancel_path is not None and cancel_path.exists():
                stopped_because = "cancelled"
                break
            if time.monotonic() >= wait_until:
                stopped_because = "idle"
                break
    if stopped_because is not None:
        stop_worker(process, reader)
    return process.wait(), stopped_because, (found[0] if found else None)


MISSING = "missing"


def worktree_start(root, step):
    """Create a detached worktree and copy Claude's uncommitted state into it."""
    root = Path(root)
    base = root / ".delegate" / "worktrees"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    wt = base / f"{step}-{stamp}"
    suffix = 2
    while wt.exists():
        wt = base / f"{step}-{stamp}-{suffix}"
        suffix += 1
    base.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["git", "worktree", "add", "--detach", str(wt), "HEAD"],
        cwd=root, capture_output=True, text=True,
    )
    if result.returncode != 0:
        print(f"git worktree add failed: {result.stderr.strip()}")
        return None
    for rel, digest in snapshot(root)["files"].items():
        target = wt / rel
        if digest is None:
            if not target.is_dir():  # a folder here (a submodule) is git's business, not ours
                target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / rel, target)
    config = root / ".delegate" / "config.json"
    if config.exists():
        (wt / ".delegate").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(config, wt / ".delegate" / "config.json")
    print(f"worktree: {wt.relative_to(root).as_posix()}")
    return wt


def read_or_missing(path):
    try:
        return Path(path).read_bytes()
    except OSError:
        return MISSING


def merge_one(root, rel, ours, base, theirs):
    """Return (ok, result) where result is bytes or MISSING."""
    if ours == base:
        return True, theirs
    if theirs == base:
        return True, ours
    if MISSING in (ours, base, theirs):
        return False, None
    try:
        for data in (ours, base, theirs):
            data.decode("utf-8")
    except UnicodeDecodeError:
        return False, None
    command = ["git", "merge-file", "-p"]
    if rel == "PLAN.md":
        command.append("--union")
    with tempfile.TemporaryDirectory() as folder:
        paths = []
        for name, data in (("ours", ours), ("base", base), ("theirs", theirs)):
            path = Path(folder) / name
            path.write_bytes(data)
            paths.append(str(path))
        try:
            result = subprocess.run(command + paths, cwd=root, capture_output=True)
        except OSError:
            return False, None
    if result.returncode != 0:
        return False, None
    return True, result.stdout


def worktree_merge(root, wt, step, inner_dir):
    root = Path(root)
    try:
        check = json.loads((inner_dir / "check.json").read_text())
    except (OSError, ValueError):
        check = {}
    paths = sorted(set(check.get("changed_files", [])) | {"PLAN.md"})
    results = {}
    conflicts = []
    for rel in paths:
        base = read_or_missing(inner_dir / "before" / rel)
        if base == MISSING:
            shown = subprocess.run(
                ["git", "show", f"HEAD:{rel}"], cwd=wt, capture_output=True
            )
            if shown.returncode == 0:
                base = shown.stdout
        theirs = read_or_missing(wt / rel)
        ours = read_or_missing(root / rel)
        ok, result = merge_one(root, rel, ours, base, theirs)
        if ok:
            results[rel] = (result, ours)
        else:
            conflicts.append(rel)
    if conflicts:
        print(f"not merged: conflict in {', '.join(conflicts)}; the worktree is kept: {wt}")
        return 1
    written = 0
    for rel, (result, ours) in results.items():
        if result == ours:
            continue
        written += 1
        target = root / rel
        if result == MISSING:
            target.unlink(missing_ok=True)
            remove_empty_parents(root, target)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(result)
    destination = root / ".delegate" / "runs" / inner_dir.name
    shutil.copytree(inner_dir, destination, dirs_exist_ok=True)
    subprocess.run(["git", "worktree", "remove", "--force", str(wt)],
                   cwd=root, capture_output=True, text=True)
    print(f"merged Step {step} from its worktree: {written} files")
    return 0


def cmd_run_worktree(args):
    root = Path(args.root)
    step = args.step
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=root, capture_output=True, text=True,
        )
        inside = probe.returncode == 0 and probe.stdout.strip() == "true"
    except OSError:
        inside = False
    if not inside:
        print("--worktree needs a git repository")
        return 2
    plan = root / "PLAN.md"
    if not plan.exists() or not any(
        line.startswith(f"## Step {step}:") for line in plan.read_text().splitlines()
    ):
        print(f"No '## Step {step}:' in PLAN.md")
        return 2
    wt = worktree_start(root, step)
    if wt is None:
        return 2
    code = cmd_run(argparse.Namespace(**{**vars(args), "root": str(wt), "worktree": False}))
    if code != 0:
        print(f"not merged: the check did not pass; the worktree is kept: {wt}")
        return code
    inner_dir = latest_run_dir(wt, step)
    if inner_dir is None:
        print(f"not merged: no run folder found; the worktree is kept: {wt}")
        return 1
    lock = root / ".delegate" / "merge.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 30
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                print(f"not merged: could not get the merge lock; the worktree is kept: {wt}")
                return 1
            time.sleep(0.1)
    try:
        return worktree_merge(root, wt, step, inner_dir)
    finally:
        lock.unlink(missing_ok=True)


def cmd_run(args):
    if getattr(args, "worktree", False):
        return cmd_run_worktree(args)
    root = Path(args.root)
    step = args.step
    plan = root / "PLAN.md"
    if not plan.exists() or not any(
        line.startswith(f"## Step {step}:") for line in plan.read_text().splitlines()
    ):
        print(f"No '## Step {step}:' in PLAN.md")
        return 2

    current_path = root / ".delegate" / "current.json"
    if current_path.exists():
        try:
            current = json.loads(current_path.read_text())
        except (OSError, ValueError):
            current = {}
        if current.get("status") == "running":
            pid = current.get("pid")
            if isinstance(pid, int) and pid_alive(pid):
                print(f"A run is already in progress (pid {pid})")
                return 2

    cancel_path = root / ".delegate" / "cancel.json"
    cancel_path.unlink(missing_ok=True)  # a stale request must not cancel this run
    cancel_no_check = False

    try:
        runner = resolve_runner(root)
    except ValueError as error:
        print(f'Bad "runner" in .delegate/config.json: {error}')
        return 2
    configured_runner = load_config(root).get("runner")
    if runner == "opencode":
        runner_name = "opencode"
    elif isinstance(configured_runner, str):
        runner_name = configured_runner
    else:
        runner_name = "custom"

    model = resolve_model(root, args.model)
    timeout = resolve_timeout(root, args.timeout)
    idle = resolve_idle(root, args.idle)
    retries = resolve_retries(root, args.retries)
    run_id, run_dir = new_run_dir(root, step)

    before = snapshot(root)
    write_json(run_dir / "before.json", before)
    copy_before_files(root, run_dir, before)

    log_rel = (Path(".delegate") / "runs" / run_id / "opencode.log").as_posix()
    state = {
        "step": step,
        "run_id": run_id,
        "status": "running",
        "model": model,
        "runner": runner_name,
        "started": now_iso(),
        "ended": None,
        "exit_code": None,
        "pid": os.getpid(),
        "log": log_rel,
        "check": None,
        "stopped_because": None,
        "models_tried": [],
        "provider_error": None,
        "retries": retries,
        "attempts": [],
        "elapsed_seconds": None,
        "usage": None,
    }
    write_json(current_path, state)
    # The Claude Code panel follows the latest run in any project through this pointer.
    pointer = Path(os.environ.get("DELEGATE_HOME") or Path.home() / ".delegate") / "latest.json"
    pointer.parent.mkdir(parents=True, exist_ok=True)
    write_json(pointer, {"root": str(root.resolve()), "run_id": run_id, "started": state["started"]})

    fallbacks = [] if args.no_fallback else resolve_fallbacks(root)
    models = [model] + [name for name in fallbacks if name != model]
    stopped_status = {"provider_error": "provider_error", "idle": "timed_out", "timeout": "timed_out", "cancelled": "cancelled"}

    # Start time in milliseconds for session lookup
    run_started_ms = int(time.time() * 1000)
    run_started_mono = time.monotonic()
    usage_job = None
    elapsed = None

    attempt = 1
    log_path = run_dir / "opencode.log"
    while True:
        attempt_dir = run_dir if attempt == 1 else run_dir / f"attempt-{attempt}"
        if attempt > 1:
            # Attempt 1 reuses the run's snapshot: a passing run never pays for a second one.
            attempt_dir.mkdir(parents=True, exist_ok=True)
            attempt_before = snapshot(root)
            write_json(attempt_dir / "before.json", attempt_before)
            copy_before_files(root, attempt_dir, attempt_before)

        attempt_log = attempt_dir / "opencode.log"
        # The panel follows state["log"], so point it at this attempt before the worker starts.
        state["log"] = attempt_log.relative_to(root).as_posix()
        write_json(current_path, state)
        with open(attempt_log, "w", encoding="utf-8") as log_handle:
            # For retries > 1, write the retry header
            if attempt > 1:
                failed_names = state["attempts"][-1]["failed"]
                note = f"--- delegate: check failed ({', '.join(failed_names)}); retry {attempt - 1} of {retries} ---\n"
                log_handle.write(note)
                log_handle.flush()
                sys.stdout.write(note)
                sys.stdout.flush()

            # Determine the prompt to use
            if attempt == 1:
                prompt = PROMPT.format(step=step, step_text=step_text(root, step) or "")
            else:
                # Build retry prompt
                prev_failed = state["attempts"][-1]["failed"]
                failures_lines = []
                for name in prev_failed:
                    if name == "suite":
                        suite_summary = state["check"]["suite"]["summary"]
                        failures_lines.append(f"- suite: {suite_summary}")
                    elif name == "report":
                        failures_lines.append(f'- report: no "### Step {step}" report in the Progress log of PLAN.md')
                failures_text = "\n".join(failures_lines)
                tail = state["check"]["suite"].get("tail", "")
                prompt = RETRY_PROMPT.format(step=step, failures=failures_text, tail=tail)

            # Find session for retry (only for attempts > 1)
            session_id = None
            if attempt > 1 and runner == "opencode":
                session_id = find_session(root, step, run_started_ms)

            # Attempt 1 walks the fallback chain; a retry stays on the model that did the work.
            for index, current_model in enumerate(models if attempt == 1 else [state["model"]]):
                state["model"] = current_model
                if attempt == 1:
                    state["models_tried"].append(current_model)
                write_json(current_path, state)

                if runner == "opencode":
                    command = [find_opencode(), "run", "-m", current_model, "--title", f"Step {step}"]
                    if session_id:
                        command.extend(["--session", session_id])
                    command.append(prompt)
                    if attempt == 1:
                        command.extend(attach_args(root, step))
                    command.extend(["--print-logs", "--log-level", "ERROR"])
                else:
                    command = [
                        item.replace("{model}", current_model).replace("{title}", f"Step {step}").replace("{prompt}", prompt)
                        for item in runner
                    ]

                exit_code, stopped_because, provider_error = run_worker(root, command, log_handle, timeout, idle, cancel_path)
                state["provider_error"] = provider_error
                if stopped_because == "cancelled":
                    try:
                        cancel_no_check = bool(json.loads(cancel_path.read_text()).get("no_check"))
                    except (OSError, ValueError, AttributeError):
                        pass
                    break

                if stopped_because != "provider_error" or attempt > 1 or index + 1 >= len(models):
                    break
                # Switch only when the failed worker left no trace
                now = snapshot(root)
                if now["files"] != before["files"] or now["tests"] != before["tests"]:
                    break
                note = f"--- delegate: {current_model} failed ({provider_error}); switching to {models[index + 1]} ---\n"
                log_handle.write(note)
                log_handle.flush()
                sys.stdout.write(note)
                sys.stdout.flush()

        # The usage export runs in the background while the check runs; the last attempt wins.
        elapsed = round(time.monotonic() - run_started_mono, 1)
        # Opt-in ("usage": true, which `delegate init` writes): the export calls opencode twice more per run.
        if runner == "opencode" and load_config(root).get("usage") is True:
            usage_job = start_usage(root, step, run_started_ms)

        # After the attempt, update state
        state["ended"] = now_iso()
        state["exit_code"] = exit_code
        state["stopped_because"] = stopped_because
        if stopped_because is not None:
            state["status"] = stopped_status[stopped_because]
        else:
            state["status"] = "finished" if exit_code == 0 else "failed"

        write_json(current_path, state)

        # Run check unless --no-check
        check_passed = True
        verdict = None
        if not (args.no_check or cancel_no_check):
            _, verdict, _ = perform_check(root, step)
            state["check"] = verdict
            # Copy check.json to attempt dir
            if attempt > 1:
                shutil.copy2(run_dir / "check.json", attempt_dir / "check.json")

            if stopped_because is not None:
                state["status"] = stopped_status[stopped_because]
            elif exit_code == 0:
                state["status"] = "checked"
            write_json(current_path, state)

            check_passed = bool(verdict and verdict["passed"])
            failed = failed_checks(verdict)
            state["attempts"].append({
                "attempt": attempt,
                "log": state["log"],
                "passed": check_passed,
                "failed": failed,
            })
            write_json(current_path, state)

            # Decide whether to retry
            should_retry = (
                attempt <= retries
                and stopped_because is None
                and failed
                and all(f in ("suite", "report") for f in failed)
            )
            if should_retry:
                attempt += 1
                state["status"] = "running"
                write_json(current_path, state)
                continue

        # No retry or check passed
        final_passed = (exit_code == 0 and check_passed and stopped_because is None)
        cancel_path.unlink(missing_ok=True)
        usage = None
        if usage_job is not None:
            usage_job[0].join(10)
            usage = usage_job[1][0]
        state["elapsed_seconds"] = elapsed
        state["usage"] = usage
        write_json(current_path, state)
        write_json(run_dir / "usage.json", usage)
        return 0 if final_passed else 1


def cmd_cancel(args):
    root = Path(args.root)
    current_path = root / ".delegate" / "current.json"
    try:
        current = json.loads(current_path.read_text())
    except (OSError, ValueError):
        current = {}
    pid = current.get("pid") if isinstance(current, dict) else None
    if not (isinstance(current, dict) and current.get("status") == "running"
            and isinstance(pid, int) and pid_alive(pid)):
        print("No run in progress")
        return 2
    write_json(root / ".delegate" / "cancel.json", {"requested": now_iso(), "no_check": bool(args.no_check)})
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        time.sleep(0.2)
        try:
            state = json.loads(current_path.read_text())
        except (OSError, ValueError):
            continue
        if state.get("status") != "running":
            print(f"Cancelled Step {current.get('step')}")
            return 0
    print("The run did not stop within 20 s")
    return 1


def remove_empty_parents(root, path):
    root = Path(root)
    parent = path.parent
    while parent != root and root in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def cmd_revert(args):
    root = Path(args.root)
    try:
        current = json.loads((root / ".delegate" / "current.json").read_text())
    except (OSError, ValueError):
        current = {}
    pid = current.get("pid") if isinstance(current, dict) else None
    if (isinstance(current, dict) and current.get("status") == "running"
            and isinstance(pid, int) and pid_alive(pid)):
        print(f"A run is in progress (pid {pid})")
        return 2
    run_dir = latest_run_dir(root, args.step)
    if run_dir is None:
        print(f"No run found for Step {args.step}")
        return 2
    try:
        check = json.loads((run_dir / "check.json").read_text())
    except (OSError, ValueError):
        print(f'No check for Step {args.step}: run "delegate check {args.step}" first')
        return 2
    try:
        old = json.loads((run_dir / "before.json").read_text())
    except (OSError, ValueError):
        # Without the snapshot every path would look new and be deleted: refuse instead.
        print(f"No before.json for Step {args.step}: nothing to revert to")
        return 2
    old_files = old.get("files", {})
    root_resolved = root.resolve()
    test_globs = resolve_test_globs(root)

    restored = deleted = skipped = 0
    for rel in sorted(check.get("changed_files", [])):
        if rel == "PLAN.md" or is_test_path(rel, test_globs) or rel == ".delegate" or rel.startswith(".delegate/"):
            continue
        target = root / rel
        if not target.resolve().is_relative_to(root_resolved):
            print(f"skipped {rel} (outside the project)")
            skipped += 1
            continue
        saved = run_dir / "before" / rel
        content = None
        if saved.is_file():
            content = saved.read_bytes()
        elif rel in old_files and old_files[rel] is None:
            pass
        elif rel in old_files:
            print(f"skipped {rel} (no copy)")
            skipped += 1
            continue
        elif old.get("files_source") == "git":
            try:
                result = subprocess.run(["git", "show", f"HEAD:{rel}"], cwd=root, capture_output=True)
            except OSError:
                result = None
            if result is not None and result.returncode == 0:
                content = result.stdout
        if content is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            print(f"restored {rel}")
            restored += 1
        else:
            if target.is_file() or target.is_symlink():
                target.unlink()
                remove_empty_parents(root, target)
            print(f"deleted {rel}")
            deleted += 1
    print(f"Reverted Step {args.step}: {restored} restored, {deleted} deleted, {skipped} skipped")
    return 0


def cmd_check(args):
    code, _, _ = perform_check(Path(args.root), args.step)
    return code


def cmd_diff(args):
    root = Path(args.root)
    run_dir = latest_run_dir(root, args.step)
    if run_dir is None:
        print(f"No run found for Step {args.step}")
        return 2
    patch = run_dir / "diff.patch"
    if not patch.exists():
        print(f"No diff.patch for Step {args.step}")
        return 2
    sys.stdout.write(patch.read_text())
    return 0


def cmd_status_all(root):
    runs_dir = root / ".delegate" / "runs"
    steps = {}
    if runs_dir.is_dir():
        for folder in sorted(runs_dir.iterdir()):
            if folder.is_dir():
                steps.setdefault(folder.name.split("-", 1)[0], []).append(folder)
    if not steps:
        print("no runs yet")
        return 0

    def order(name):
        return (0, int(name), "") if name.isdigit() else (1, 0, name)

    def read(path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    for name in sorted(steps, key=order):
        folders = steps[name]
        turns = tokens = 0
        cost = 0.0
        for folder in folders:
            usage = read(folder / "usage.json")
            if isinstance(usage, dict):
                turns += usage.get("turns") or 0
                tokens += usage.get("tokens") or 0
                cost += usage.get("cost") or 0
        check = read(folders[-1] / "check.json")
        last = "no check" if not isinstance(check, dict) else ("PASS" if check.get("passed") else "FAIL")
        print(f"Step {name}: {len(folders)} runs, last {last}, {turns} turns, {tokens} tokens, ${cost:.2f}")
    return 0


def cmd_status(args):
    root = Path(args.root)
    if getattr(args, "all", False):
        return cmd_status_all(root)
    path = root / ".delegate" / "current.json"
    if not path.exists():
        print("no runs yet")
        return 0
    data = json.loads(path.read_text())
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"step: {data.get('step')}")
    print(f"status: {data.get('status')}")
    print(f"model: {data.get('model')}")
    print(f"started: {data.get('started')}")
    print(f"ended: {data.get('ended')}")
    if data.get("elapsed_seconds") is not None:
        print(f"elapsed: {data['elapsed_seconds']}s")
    usage = data.get("usage")
    if isinstance(usage, dict):
        print(f"usage: {usage.get('turns', 0)} turns, {usage.get('tokens', 0)} tokens "
              f"({usage.get('input', 0)} in, {usage.get('output', 0)} out), ${usage.get('cost', 0):.2f}")
    stopped = data.get("stopped_because")
    if stopped:
        print(f"stopped: {stopped}")
    tried = data.get("models_tried") or []
    if len(tried) > 1:
        print(f"models tried: {', '.join(tried)}")
    if data.get("provider_error"):
        print(f"provider error: {data['provider_error']}")
    attempts = data.get("attempts") or []
    if len(attempts) > 1:
        print(f"attempts: {len(attempts)}")
    check = data.get("check")
    if check is not None:
        print(f"check: {'PASS' if check.get('passed') else 'FAIL'}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="delegate")
    parser.add_argument("--version", action="version", version=f"delegate {VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init")
    init_parser.add_argument("--no-global", action="store_true")
    init_parser.add_argument("--root", default=".")
    init_parser.set_defaults(func=cmd_init)

    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("step")
    run_parser.add_argument("--model")
    run_parser.add_argument("--timeout", type=float)
    run_parser.add_argument("--idle", type=float)
    run_parser.add_argument("--retries", type=int)
    run_parser.add_argument("--no-fallback", action="store_true")
    run_parser.add_argument("--no-check", action="store_true")
    run_parser.add_argument("--worktree", action="store_true")
    run_parser.add_argument("--root", default=".")
    run_parser.set_defaults(func=cmd_run)

    cancel_parser = subparsers.add_parser("cancel")
    cancel_parser.add_argument("--no-check", action="store_true")
    cancel_parser.add_argument("--root", default=".")
    cancel_parser.set_defaults(func=cmd_cancel)

    revert_parser = subparsers.add_parser("revert")
    revert_parser.add_argument("step")
    revert_parser.add_argument("--root", default=".")
    revert_parser.set_defaults(func=cmd_revert)

    check_parser = subparsers.add_parser("check")
    check_parser.add_argument("step")
    check_parser.add_argument("--root", default=".")
    check_parser.set_defaults(func=cmd_check)

    diff_parser = subparsers.add_parser("diff")
    diff_parser.add_argument("step")
    diff_parser.add_argument("--root", default=".")
    diff_parser.set_defaults(func=cmd_diff)

    status_parser = subparsers.add_parser("status")
    status_parser.add_argument("--json", action="store_true")
    status_parser.add_argument("--all", action="store_true")
    status_parser.add_argument("--root", default=".")
    status_parser.set_defaults(func=cmd_status)

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
