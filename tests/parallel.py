"""Run every tests/test_*.py module in its own process, all at the same time, and print one unittest-style summary.

The same tests as `python3 -m unittest discover -s tests`, in less time: each module is independent (own temporary
folders, own environment). Use: python3 tests/parallel.py. The last lines are `Ran N tests` and `OK` or `FAILED`,
so delegate's suite line reads it like unittest; the output of a failed module is printed in full first."""
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parent


def run_module(path):
    result = subprocess.run([sys.executable, "-m", "unittest", f"tests.{path.stem}"],
                            cwd=TESTS.parent, capture_output=True, text=True)
    return path.stem, result.returncode, result.stdout + result.stderr


def main():
    modules = sorted(TESTS.glob("test_*.py"))
    with ThreadPoolExecutor(max_workers=min(len(modules), os.cpu_count() or 4)) as pool:
        results = list(pool.map(run_module, modules))
    total = 0
    failed = []
    for name, code, output in results:
        # unittest writes its own summary last (on stderr), after anything the tests printed.
        counts = re.findall(r"^Ran (\d+) tests?", output, re.MULTILINE)
        total += int(counts[-1]) if counts else 0
        if code != 0:
            failed.append(name)
            sys.stdout.write(f"===== {name} =====\n{output}\n")
    print(f"Ran {total} tests in {len(modules)} modules")
    print()
    print("OK" if not failed else f"FAILED (modules={len(failed)}: {', '.join(failed)})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
