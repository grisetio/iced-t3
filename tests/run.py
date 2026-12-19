#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*, verbose: bool = False, exclude: tuple[str, ...] = ()) -> int:
    files = []
    for folder in ("tests", "checks/no-comments"):
        for path in sorted((ROOT / folder).glob("test_*.py")):
            relative = path.relative_to(ROOT)
            if str(relative) not in exclude:
                files.append(relative)
    if not files:
        print("No test modules found", file=sys.stderr)
        return 1

    def run_module(path: Path) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(path.parent), "-p", path.name]
        if verbose:
            cmd.append("-v")
        return subprocess.run(
            cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
        )

    failed = False
    with ThreadPoolExecutor(max_workers=min(len(files), os.cpu_count() or 4)) as pool:
        for path, result in zip(files, pool.map(run_module, files)):
            if verbose or result.returncode:
                status = "FAIL" if result.returncode else "OK"
                print(f"== {path}: {status} ==")
                print(result.stdout, end="")
            else:
                summary = re.search(r"^Ran (.+)\n\n(.+)$", result.stdout, re.MULTILINE)
                print(f"{path}: {summary[2]}, {summary[1]}" if summary else f"{path}: OK")
            failed |= result.returncode != 0
    return int(failed)


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["-v"], ["--verbose"]):
        print("usage: python3 tests/run.py [-v | --verbose]", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(run(verbose=len(sys.argv) > 1))
