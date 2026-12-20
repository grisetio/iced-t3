"""Offline tests for scripts/t3_bump_ci.py. Network tests use a loopback server only."""

from __future__ import annotations

import base64
import contextlib
import http.server
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "t3_bump_ci.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("t3_bump_ci", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["t3_bump_ci"] = module
    spec.loader.exec_module(module)
    return module


ci = _load_module()

MAIN_SHA = "a" * 40
HEAD_SHA = "b" * 40
REPO = "grisetio/iced-t3"
BASE = "/repos/grisetio/iced-t3"
CANDIDATE = {"tag": "v1.2.3", "assets": {"x": "y"}}


def pull(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "number": 7,
        "head": {"ref": "chore/bump-t3", "sha": HEAD_SHA},
        "base": {"ref": "main"},
        "auto_merge": {"merge_method": "squash"},
    }
    data.update(overrides)
    return data


def contents(document: Any) -> dict[str, Any]:
    raw = json.dumps(document).encode("utf-8")
    return {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii")}


class FakeApi:
    def __init__(self, pulls: Any, parents: list[str] | None = None, pinned: Any = None) -> None:
        self.responses = {
            f"{BASE}/pulls": pulls,
            f"{BASE}/commits/{HEAD_SHA}": {"parents": [{"sha": p} for p in (parents or [MAIN_SHA])]},
            f"{BASE}/contents/releases/upstream.json": contents(CANDIDATE if pinned is None else pinned),
        }
        self.calls: list[tuple[str, Any]] = []

    def __call__(self, path: str, query: dict[str, str] | None) -> Any:
        self.calls.append((path, query))
        return self.responses[path]


class DedupeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.candidate = Path(self.tmp.name) / "candidate.json"
        self.candidate.write_text(json.dumps(CANDIDATE), encoding="utf-8")

    def run_dedupe(self, api: FakeApi) -> tuple[bool, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = ci.is_duplicate(api, REPO, MAIN_SHA, self.candidate)
        return result, stderr.getvalue()

    def test_matching_pull_request_is_duplicate(self) -> None:
        api = FakeApi([pull()])
        result, log = self.run_dedupe(api)
        self.assertTrue(result)
        self.assertIn("already pins 'v1.2.3'", log)
        self.assertEqual(
            api.calls[0],
            (f"{BASE}/pulls", {"state": "open", "head": "grisetio:chore/bump-t3", "base": "main"}),
        )
        self.assertEqual(api.calls[2][1], {"ref": HEAD_SHA})

    def test_wrong_parent_proceeds(self) -> None:
        result, log = self.run_dedupe(FakeApi([pull()], parents=["c" * 40]))
        self.assertFalse(result)
        self.assertIn("not current main", log)

    def test_merge_commit_with_two_parents_proceeds(self) -> None:
        result, _ = self.run_dedupe(FakeApi([pull()], parents=[MAIN_SHA, "c" * 40]))
        self.assertFalse(result)

    def test_wrong_content_proceeds(self) -> None:
        result, log = self.run_dedupe(FakeApi([pull()], pinned={"tag": "v1.2.2"}))
        self.assertFalse(result)
        self.assertIn("pins 'v1.2.2', candidate pins 'v1.2.3'", log)

    def test_missing_auto_merge_proceeds(self) -> None:
        for auto_merge in (None, {"merge_method": "merge"}, {"merge_method": None}, "squash"):
            with self.subTest(auto_merge=auto_merge):
                api = FakeApi([pull(auto_merge=auto_merge)])
                result, log = self.run_dedupe(api)
                self.assertFalse(result)
                self.assertIn("does not have squash auto-merge enabled", log)
                self.assertEqual(len(api.calls), 1)

    def test_wrong_branch_or_base_proceeds(self) -> None:
        for overrides in (
            {"head": {"ref": "feature", "sha": HEAD_SHA}},
            {"base": {"ref": "release"}},
        ):
            with self.subTest(overrides=overrides):
                result, _ = self.run_dedupe(FakeApi([pull(**overrides)]))
                self.assertFalse(result)

    def test_invalid_head_sha_proceeds(self) -> None:
        api = FakeApi([pull(head={"ref": "chore/bump-t3", "sha": "../../evil"})])
        result, log = self.run_dedupe(api)
        self.assertFalse(result)
        self.assertIn("invalid head SHA", log)
        self.assertEqual(len(api.calls), 1)

    def test_no_open_pull_request_proceeds(self) -> None:
        result, log = self.run_dedupe(FakeApi([]))
        self.assertFalse(result)
        self.assertIn("no open bump pull request", log)

    def test_invalid_inputs_raise(self) -> None:
        for repository, main_sha in (("noslash", MAIN_SHA), ("a/b/c", MAIN_SHA), (REPO, "abc")):
            with self.subTest(repository=repository, main_sha=main_sha):
                with self.assertRaises(ci.BumpError):
                    ci.is_duplicate(FakeApi([pull()]), repository, main_sha, self.candidate)


class LoopbackHandler(http.server.BaseHTTPRequestHandler):
    hits: list[tuple[str, str | None]] = []

    def do_GET(self) -> None:
        type(self).hits.append((self.path, self.headers.get("Authorization")))
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/target")
            self.end_headers()
        elif self.path.startswith("/target"):
            body = json.dumps({"leaked": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(500)
            self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


class NetworkTests(unittest.TestCase):
    def setUp(self) -> None:
        LoopbackHandler.hits = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.api = f"http://127.0.0.1:{self.server.server_port}"
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.candidate = Path(self.tmp.name) / "candidate.json"
        self.candidate.write_text(json.dumps(CANDIDATE), encoding="utf-8")

    def test_redirect_is_refused_before_following(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            ci.get_json("/redirect", None, token="secret-token", api=self.api)
        self.addCleanup(caught.exception.close)
        self.assertEqual(caught.exception.code, 302)
        self.assertIn("refusing redirect", str(caught.exception.reason))
        self.assertEqual(LoopbackHandler.hits, [("/redirect", "Bearer secret-token")])

    def test_api_error_fails_open_to_proceed(self) -> None:
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "secret-token"}), contextlib.redirect_stderr(stderr):
            verdict = ci.dedupe_verdict(REPO, MAIN_SHA, self.candidate, api=self.api)
        self.assertEqual(verdict, "proceed")
        self.assertIn("check failed, continuing with the bump: HTTPError", stderr.getvalue())
        self.assertNotIn("secret-token", stderr.getvalue())
        self.assertEqual(len(LoopbackHandler.hits), 1)
        self.assertTrue(LoopbackHandler.hits[0][0].startswith(f"{BASE}/pulls?"))

    def test_cli_without_token_fails_open_to_proceed(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(
            stdout
        ), contextlib.redirect_stderr(stderr):
            code = ci.main(
                ["dedupe", "--repository", REPO, "--main-sha", MAIN_SHA, "--candidate", str(self.candidate)]
            )
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), "proceed\n")
        self.assertIn("KeyError", stderr.getvalue())

    def test_cli_duplicate_verdict(self) -> None:
        api = FakeApi([pull()])
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}), mock.patch.object(
            ci, "get_json", side_effect=lambda path, query, **_: api(path, query)
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = ci.main(
                ["dedupe", "--repository", REPO, "--main-sha", MAIN_SHA, "--candidate", str(self.candidate)]
            )
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), "duplicate\n")


class WriteOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pin = self.root / "upstream.json"
        self.output = self.root / "github_output"
        self.output.write_text("existing=1\n", encoding="utf-8")

    def run_main(self, document: Any) -> tuple[int, str]:
        self.pin.write_text(json.dumps(document), encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = ci.main(["write-output", "--pin", str(self.pin), "--github-output", str(self.output)])
        return code, stderr.getvalue()

    def test_valid_tag_appends_outputs(self) -> None:
        code, _ = self.run_main({"tag": "v0.0.16-rc.1+build_2"})
        self.assertEqual(code, 0)
        self.assertEqual(
            self.output.read_text(encoding="utf-8"),
            "existing=1\nchanged=true\nnew_tag=v0.0.16-rc.1+build_2\n",
        )

    def test_unsafe_tag_is_refused(self) -> None:
        for tag in ("v1\nchanged=false", "-v1", "v1 2", "", "v1;rm", "../v1", 12, None):
            with self.subTest(tag=tag):
                code, err = self.run_main({"tag": tag})
                self.assertEqual(code, 1)
                self.assertIn("refusing unsafe release tag", err)
                self.assertEqual(self.output.read_text(encoding="utf-8"), "existing=1\n")

    def test_non_object_json_is_refused(self) -> None:
        for document in (["v1"], "v1", 1):
            with self.subTest(document=document):
                code, err = self.run_main(document)
                self.assertEqual(code, 1)
                self.assertIn("is not a JSON object", err)
                self.assertEqual(self.output.read_text(encoding="utf-8"), "existing=1\n")

    def test_isolated_mode_subprocess(self) -> None:
        self.pin.write_text(json.dumps({"tag": "v2.0.0"}), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "write-output", "--pin", str(self.pin), "--github-output", str(self.output)],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.output.read_text(encoding="utf-8").endswith("changed=true\nnew_tag=v2.0.0\n"))


class ApplyArtifactTests(unittest.TestCase):
    TAG = "v1.2.3"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = Path(self.tmp.name) / "repo"
        self.artifact = self.dest / ".bump-artifact"
        for rel in sorted(ci.ARTIFACT_FILES):
            target = self.dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({"old": True}), encoding="utf-8")
            staged = self.artifact / rel
            staged.parent.mkdir(parents=True, exist_ok=True)
            document = {"tag": self.TAG} if rel == ci.PIN_PATH else {"compiled": rel}
            staged.write_text(json.dumps(document), encoding="utf-8")

    def run_main(self, tag: str | None = None) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = ci.main(
                [
                    "apply-artifact",
                    "--artifact",
                    str(self.artifact),
                    "--dest",
                    str(self.dest),
                    f"--tag={self.TAG if tag is None else tag}",
                ]
            )
        return code, stderr.getvalue()

    def assert_refused(self, message: str, tag: str | None = None) -> None:
        code, err = self.run_main(tag)
        self.assertEqual(code, 1)
        self.assertIn(message, err)
        self.assertTrue(self.artifact.exists())
        for rel in ci.ARTIFACT_FILES:
            path = self.dest / rel
            if not path.is_symlink():
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"old": True})

    def test_valid_artifact_is_applied_and_removed(self) -> None:
        code, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assertFalse(self.artifact.exists())
        self.assertEqual(json.loads((self.dest / ci.PIN_PATH).read_text(encoding="utf-8")), {"tag": self.TAG})
        for rel in ci.ARTIFACT_FILES - {ci.PIN_PATH}:
            self.assertEqual(json.loads((self.dest / rel).read_text(encoding="utf-8")), {"compiled": rel})

    def test_unexpected_file_is_refused(self) -> None:
        (self.artifact / "extra.json").write_text("{}", encoding="utf-8")
        self.assert_refused("unexpected=['extra.json'] missing=[]")

    def test_missing_file_is_refused(self) -> None:
        (self.artifact / "manifest/examples/full-compiled.json").unlink()
        self.assert_refused("missing=['manifest/examples/full-compiled.json']")

    def test_symlink_file_in_artifact_is_refused(self) -> None:
        path = self.artifact / "manifest/examples/full-compiled.json"
        path.unlink()
        path.symlink_to(self.dest / "manifest/examples/minimal-compiled.json")
        self.assert_refused("artifact contains a symlink: manifest/examples/full-compiled.json")

    def test_symlink_directory_in_artifact_is_refused(self) -> None:
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (self.artifact / "evil").symlink_to(outside, target_is_directory=True)
        self.assert_refused("artifact contains a symlink: evil")

    def test_symlink_artifact_root_is_refused(self) -> None:
        real = Path(self.tmp.name) / "real-artifact"
        self.artifact.rename(real)
        self.artifact.symlink_to(real, target_is_directory=True)
        self.assert_refused("is not a real directory")

    def test_fifo_in_artifact_is_refused(self) -> None:
        os.mkfifo(self.artifact / "pipe")
        self.assert_refused("artifact contains a non-regular file: pipe")

    def test_symlink_at_destination_is_refused(self) -> None:
        victim = Path(self.tmp.name) / "victim.json"
        victim.write_text("{}", encoding="utf-8")
        target = self.dest / "manifest/examples/full-compiled.json"
        target.unlink()
        target.symlink_to(victim)
        self.assert_refused("refusing to overwrite symlink: manifest/examples/full-compiled.json")
        self.assertEqual(victim.read_text(encoding="utf-8"), "{}")

    def test_symlink_destination_directory_is_refused(self) -> None:
        elsewhere = Path(self.tmp.name) / "elsewhere"
        (self.dest / "manifest/examples").rename(elsewhere)
        (self.dest / "manifest/examples").symlink_to(elsewhere, target_is_directory=True)
        self.assert_refused("refusing to write through non-directory or symlink")
        self.assertEqual(
            json.loads((elsewhere / "full-compiled.json").read_text(encoding="utf-8")), {"old": True}
        )

    def test_tag_mismatch_is_refused(self) -> None:
        self.assert_refused("tag does not match the bump job output", tag="v9.9.9")

    def test_unsafe_tag_is_refused(self) -> None:
        self.assert_refused("refusing unsafe release tag", tag="v1\nx")

    def test_non_object_json_is_refused(self) -> None:
        (self.artifact / "manifest/examples/full-compiled.json").write_text("[]", encoding="utf-8")
        self.assert_refused("manifest/examples/full-compiled.json is not a JSON object")

    def test_invalid_json_is_refused(self) -> None:
        (self.artifact / "manifest/examples/full-compiled.json").write_text("{", encoding="utf-8")
        self.assert_refused("is not valid JSON")


if __name__ == "__main__":
    unittest.main()
