"""Tests for the parallel test runner in ``tests/run.py``."""

import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

RUN_PATH = Path(__file__).resolve().parent / "run.py"
SPEC = importlib.util.spec_from_file_location("iced_t3_tests_run", RUN_PATH)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)

PASSING = """
import unittest


class Passing(unittest.TestCase):
    def test_one(self):
        self.assertTrue(True)

    def test_two(self):
        self.assertEqual(1, 1)
"""

FAILING = """
import unittest


class Failing(unittest.TestCase):
    def test_broken(self):
        self.fail("deliberate failure in {name}")
"""

EXITING = """
import os

print("exiting from {name}", flush=True)
os._exit({code})
"""

KILLED = """
import os
import signal

os.kill(os.getpid(), signal.SIGKILL)
"""

EMPTY = """
import unittest
"""


class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "tests").mkdir()
        (self.root / "checks" / "no-comments").mkdir(parents=True)

    def write(self, relative: str, body: str) -> None:
        (self.root / relative).write_text(textwrap.dedent(body), encoding="utf-8")

    def run_suite(self, **kwargs) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runner.run(root=self.root, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def test_success_is_concise(self) -> None:
        self.write("tests/test_b.py", PASSING)
        self.write("checks/no-comments/test_a.py", PASSING)
        code, out, _ = self.run_suite()
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 2, out)
        self.assertRegex(lines[0], r"^checks/no-comments/test_a\.py: OK, 2 tests in \S+s$")
        self.assertRegex(lines[1], r"^tests/test_b\.py: OK, 2 tests in \S+s$")
        self.assertNotIn("test_one", out)

    def test_verbose_prints_per_test_output(self) -> None:
        self.write("tests/test_a.py", PASSING)
        code, out, _ = self.run_suite(verbose=True)
        self.assertEqual(code, 0)
        self.assertIn("== tests/test_a.py: OK ==", out)
        self.assertIn("test_one", out)
        self.assertIn("test_two", out)

    def test_main_accepts_verbose_flags(self) -> None:
        for argv, verbose in (([], False), (["-v"], True), (["--verbose"], True)):
            with self.subTest(argv=argv), mock.patch.object(runner, "run", return_value=0) as run:
                self.assertEqual(runner.main(argv), 0)
                run.assert_called_once_with(verbose=verbose)

    def test_single_failure_prints_output_and_exits_one(self) -> None:
        self.write("tests/test_a.py", PASSING)
        self.write("tests/test_b.py", FAILING.format(name="b"))
        code, out, _ = self.run_suite()
        self.assertEqual(code, 1)
        self.assertRegex(out, r"(?m)^tests/test_a\.py: OK, 2 tests")
        self.assertIn("== tests/test_b.py: FAIL (exit 1) ==", out)
        self.assertIn("deliberate failure in b", out)

    def test_multiple_failures_return_first_code_in_sorted_order(self) -> None:
        self.write("tests/test_a.py", PASSING)
        self.write("tests/test_c.py", FAILING.format(name="c"))
        self.write("tests/test_b.py", EXITING.format(name="b", code=7))
        self.write("checks/no-comments/test_z.py", EXITING.format(name="z", code=3))
        code, out, _ = self.run_suite()
        self.assertEqual(code, 3)
        z = out.index("== checks/no-comments/test_z.py: FAIL (exit 3) ==")
        b = out.index("== tests/test_b.py: FAIL (exit 7) ==")
        c = out.index("== tests/test_c.py: FAIL (exit 1) ==")
        self.assertLess(z, b)
        self.assertLess(b, c)
        self.assertIn("exiting from z", out)
        self.assertIn("exiting from b", out)
        self.assertIn("deliberate failure in c", out)

    def test_nonzero_code_is_not_collapsed(self) -> None:
        self.write("tests/test_a.py", EXITING.format(name="a", code=7))
        self.write("tests/test_b.py", FAILING.format(name="b"))
        code, _, _ = self.run_suite()
        self.assertEqual(code, 7)

    def test_module_without_tests_preserves_exit_five(self) -> None:
        self.write("tests/test_a.py", EMPTY)
        code, out, _ = self.run_suite()
        self.assertEqual(code, 5)
        self.assertIn("== tests/test_a.py: FAIL (exit 5) ==", out)

    def test_empty_discovery_exits_five(self) -> None:
        code, out, err = self.run_suite()
        self.assertEqual(code, 5)
        self.assertEqual(out, "")
        self.assertIn("No test modules found", err)

    def test_excluded_modules_count_as_empty_discovery(self) -> None:
        self.write("tests/test_a.py", PASSING)
        code, _, _ = self.run_suite(exclude=("tests/test_a.py",))
        self.assertEqual(code, 5)

    def test_signal_exit_maps_to_128_plus_signal(self) -> None:
        self.write("tests/test_a.py", KILLED)
        code, out, _ = self.run_suite()
        self.assertEqual(code, 137)
        self.assertIn("== tests/test_a.py: FAIL (exit 137) ==", out)

    def test_exit_status_mapping(self) -> None:
        self.assertEqual(runner.exit_status(0), 0)
        self.assertEqual(runner.exit_status(5), 5)
        self.assertEqual(runner.exit_status(-9), 137)
        self.assertEqual(runner.exit_status(-15), 143)

    def test_bad_flags_exit_two(self) -> None:
        for argv in (["--bogus"], ["-v", "-v"], ["--verbose", "extra"]):
            with self.subTest(argv=argv):
                result = subprocess.run(
                    [sys.executable, str(RUN_PATH), *argv],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("usage: python3 tests/run.py", result.stderr)


if __name__ == "__main__":
    unittest.main()
