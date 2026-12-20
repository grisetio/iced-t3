#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
NO_TESTS_EXIT = 5
USAGE = "usage: python3 tests/run.py [-v | --verbose]"


def exit_status(returncode: int) -> int:
    """Map a subprocess return code to a shell-style exit status."""
    return 128 - returncode if returncode < 0 else returncode


def discover(root: Path, exclude: tuple[str, ...] = ()) -> list[Path]:
    """Return test modules relative to root in deterministic sorted order."""
    files = []
    for folder in ("tests", "checks/no-comments"):
        for path in (root / folder).glob("test_*.py"):
            relative = path.relative_to(root)
            if str(relative) not in exclude:
                files.append(relative)
    return sorted(files, key=str)


def run(*, verbose: bool = False, exclude: tuple[str, ...] = (), root: Path = ROOT) -> int:
    """Run every discovered module in parallel and return the first nonzero exit status."""
    files = discover(root, exclude)
    if not files:
        print("No test modules found", file=sys.stderr)
        return NO_TESTS_EXIT

    def run_module(path: Path) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(path.parent), "-p", path.name]
        if verbose:
            cmd.append("-v")
        return subprocess.run(
            cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
        )

    status = 0
    with ThreadPoolExecutor(max_workers=min(len(files), os.cpu_count() or 4)) as pool:
        for path, result in zip(files, pool.map(run_module, files)):
            code = exit_status(result.returncode)
            if verbose or code:
                print(f"== {path}: {'FAIL (exit ' + str(code) + ')' if code else 'OK'} ==")
                print(result.stdout, end="")
            else:
                summary = re.search(r"^Ran (.+)\n\n(.+)$", result.stdout, re.MULTILINE)
                print(f"{path}: {summary[2]}, {summary[1]}" if summary else f"{path}: OK")
            if code and not status:
                status = code
    return status


def main(argv: list[str]) -> int:
    """Parse the command line and run the suite."""
    if argv not in ([], ["-v"], ["--verbose"]):
        print(USAGE, file=sys.stderr)
        return 2
    return run(verbose=bool(argv))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
