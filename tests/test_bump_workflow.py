"""Unit tests for tools/bump_workflow.py against a stateful fake GitHub."""

from __future__ import annotations

import base64
import contextlib
import copy
import datetime
import email.message
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))

import bump_workflow as bw

REPOSITORY = "octo/adapter"
UPSTREAM = "upstream/t3code"
BOT = "bump-app[bot]"
TOKEN = "test-token-value"
MAIN_SHA = "a" * 40
BUMP_SHA = "b" * 40
HELD_SHA = "c" * 40
OTHER_SHA = "d" * 40
OLD_TAG = "v1.0.0"
NEW_TAG = "v1.1.0"
NEWER_TAG = "v1.2.0"


def stamp(age_seconds: int) -> str:
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age_seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_pin(tag: str, published: str = "2026-01-01T00:00:00Z", salt: str = "") -> dict:
    version = tag.lstrip("vV")
    platforms = {}
    for system, suffix in bw.PLATFORMS.items():
        name = f"t3-{version}-{suffix}.tar.gz"
        digest = hashlib.sha256((name + salt).encode()).digest()
        platforms[system] = {
            "asset": name,
            "hash": "sha256-" + base64.b64encode(digest).decode(),
            "sha256": digest.hex(),
            "url": f"https://github.com/{UPSTREAM}/releases/download/{tag}/{name}",
        }
    return {
        "platforms": platforms,
        "publishedAt": published,
        "repo": UPSTREAM,
        "tag": tag,
        "version": version,
    }


def make_release(tag: str, published: str = "2026-01-01T00:00:00Z", salt: str = "") -> dict:
    pin = make_pin(tag, published, salt)
    return {
        "tag_name": tag,
        "draft": False,
        "created_at": published,
        "published_at": published,
        "assets": [
            {
                "name": entry["asset"],
                "state": "uploaded",
                "digest": "sha256:" + entry["sha256"],
                "browser_download_url": entry["url"],
            }
            for entry in pin["platforms"].values()
        ],
    }


class FakeGitHub:
    def __init__(self) -> None:
        self.releases = {OLD_TAG: make_release(OLD_TAG), NEW_TAG: make_release(NEW_TAG)}
        self.latest = NEW_TAG
        self.refs = {"main": MAIN_SHA}
        self.pulls: list[dict] = []
        self.commits: dict[int, list[dict]] = {}
        self.files: dict[int, list[dict]] = {}
        self.pins: dict[str, object] = {}
        self.failures: dict[str, int | Exception] = {}
        self.requests: list[urllib.request.Request] = []
        self.gh_calls: list[list[str]] = []
        self.gh_applies = True
        self.merge_immediately = False

    def add_pull(
        self,
        branch: str,
        sha: str,
        *,
        number: int = 7,
        tag: str = NEW_TAG,
        auto_merge: str | None = None,
        base: str = "main",
        head_repo: str = REPOSITORY,
        login: str = BOT,
        kind: str = "Bot",
    ) -> dict:
        pull = {
            "number": number,
            "state": "open",
            "merged": False,
            "user": {"login": login, "type": kind},
            "base": {"ref": base},
            "head": {"ref": branch, "sha": sha, "repo": {"full_name": head_repo}},
            "auto_merge": None if auto_merge is None else {"merge_method": auto_merge},
        }
        self.pulls.append(pull)
        self.commits[number] = [
            {
                "sha": sha,
                "author": {"login": login, "type": kind},
                "committer": {"login": "web-flow" if kind == "Bot" else login},
                "commit": {"verification": {"verified": True}},
            }
        ]
        self.files[number] = [{"filename": name} for name in sorted(bw.ALLOWLIST)]
        self.pins[sha] = make_pin(tag)
        if head_repo == REPOSITORY:
            self.refs[branch] = sha
        return pull

    def push_manual_commit(self, pull: dict, sha: str) -> None:
        self.commits[pull["number"]].append(
            {
                "sha": sha,
                "author": {"login": "human", "type": "User"},
                "committer": {"login": "human"},
                "commit": {"verification": {"verified": False}},
            }
        )
        pull["head"]["sha"] = sha
        self.refs[pull["head"]["ref"]] = sha

    def send(self, request: urllib.request.Request) -> bytes:
        self.requests.append(request)
        parts = urllib.parse.urlsplit(request.full_url)
        if (parts.scheme, parts.netloc) != ("https", "api.github.com"):
            raise AssertionError(f"unexpected request: {request.full_url}")
        for fragment, failure in self.failures.items():
            if fragment in request.full_url:
                if isinstance(failure, Exception):
                    raise failure
                raise self.http_error(request.full_url, failure)
        document = self.route(parts.path, dict(urllib.parse.parse_qsl(parts.query)))
        if document is None:
            raise self.http_error(request.full_url, 404)
        return document if isinstance(document, bytes) else json.dumps(document).encode()

    @staticmethod
    def http_error(url: str, code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(url, code, "error", email.message.Message(), io.BytesIO())

    def route(self, path: str, query: dict[str, str]) -> object:
        releases = f"/repos/{UPSTREAM}/releases/"
        if path == releases + "latest":
            return self.releases[self.latest]
        if path.startswith(releases + "tags/"):
            return self.releases.get(urllib.parse.unquote(path.removeprefix(releases + "tags/")))
        base = f"/repos/{REPOSITORY}/"
        if not path.startswith(base):
            raise AssertionError(f"unexpected path: {path}")
        rest = path.removeprefix(base)
        if rest == "pulls":
            if query.keys() != {"state", "head", "per_page"} or query["state"] != "open":
                raise AssertionError(f"unexpected pull request query: {query}")
            owner, branch = query["head"].split(":", 1)
            return [
                pull
                for pull in self.pulls
                if pull["state"] == "open"
                and pull["head"]["ref"] == branch
                and pull["head"]["repo"]["full_name"].split("/")[0] == owner
            ]
        if rest.startswith("git/ref/heads/"):
            branch = rest.removeprefix("git/ref/heads/")
            sha = self.refs.get(branch)
            return sha and {"ref": f"refs/heads/{branch}", "object": {"sha": sha}}
        if rest == f"contents/{bw.PIN}":
            pin = self.pins.get(query["ref"])
            if pin is None:
                return None
            data = pin if isinstance(pin, bytes) else json.dumps(pin).encode()
            return {"encoding": "base64", "content": base64.encodebytes(data).decode()}
        if rest.startswith("pulls/"):
            number, _, detail = rest.removeprefix("pulls/").partition("/")
            if detail == "commits":
                return self.commits[int(number)]
            if detail == "files":
                return self.files[int(number)]
            return next((pull for pull in self.pulls if pull["number"] == int(number)), None)
        raise AssertionError(f"unexpected path: {path}")

    def run(self, argv: list[str], **options: object) -> subprocess.CompletedProcess:
        if argv[:3] != ["gh", "pr", "merge"]:
            raise AssertionError(f"unexpected command: {argv}")
        if options["check"] is not True:
            raise AssertionError("gh exit status is ignored")
        environment = options["env"]
        if environment["GH_TOKEN"] != TOKEN or environment["GH_REPO"] != REPOSITORY:
            raise AssertionError("gh ran without the token or repository in its environment")
        if any(TOKEN in argument for argument in argv):
            raise AssertionError("token leaked into argv")
        self.gh_calls.append(argv[3:])
        pull = next(pull for pull in self.pulls if str(pull["number"]) == argv[-1])
        if self.gh_applies:
            if "--disable-auto" in argv:
                pull["auto_merge"] = None
            elif self.merge_immediately:
                pull.update(state="closed", merged=True)
            else:
                pull["auto_merge"] = {"merge_method": "squash"}
        return subprocess.CompletedProcess(argv, 0)


class BumpTestCase(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = pathlib.Path(scratch.name)
        self.output = self.tmp / "github-output"
        self.github = FakeGitHub()
        environment = {"GITHUB_TOKEN": TOKEN, "GH_TOKEN": TOKEN}
        for patcher in (
            mock.patch.object(bw, "send", self.github.send),
            mock.patch.object(bw.time, "sleep"),
            mock.patch.dict(os.environ, environment),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def invoke(self, *arguments: str) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = bw.main(list(arguments))
        self.assertNotIn(TOKEN, stderr.getvalue())
        return code, stderr.getvalue()

    def outputs(self) -> dict[str, str]:
        if not self.output.exists():
            return {}
        return dict(line.split("=", 1) for line in self.output.read_text().splitlines())


class ProbeTests(BumpTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.pin = self.tmp / "upstream.json"
        self.pin.write_text(json.dumps(make_pin(OLD_TAG)))

    def probe(self, event: str = "schedule", **overrides: str) -> tuple[int, str]:
        self.output.unlink(missing_ok=True)
        options = {
            "repository": REPOSITORY,
            "event-name": event,
            "github-ref": "refs/heads/main",
            "main-sha": MAIN_SHA,
            "upstream-json": str(self.pin),
            "input-tag": "",
            "github-output": str(self.output),
        }
        options.update({key.replace("_", "-"): value for key, value in overrides.items()})
        return self.invoke("probe", *(f"--{key}={value}" for key, value in options.items()))

    def assert_skips(self, text: str = "", **options: str) -> None:
        code, log = self.probe(**options)
        self.assertEqual((code, self.outputs()), (0, {"needs_bump": "false"}), log)
        self.assertIn(text, log)

    def assert_fails(self, text: str, **options: str) -> None:
        code, log = self.probe(**options)
        self.assertEqual((code, self.outputs()), (1, {}), log)
        self.assertIn(text, log)

    def assert_bumps(self, tag: str = NEW_TAG, expected_head: str = "", **options: str) -> None:
        code, log = self.probe(**options)
        self.assertEqual(code, 0, log)
        self.assertEqual(
            self.outputs(),
            {
                "needs_bump": "true",
                "candidate_tag": tag,
                "main_sha": MAIN_SHA,
                "expected_bump_head_sha": expected_head,
                "reconcile_action": "",
            },
        )

    def assert_reconciles(self, action: str, sha: str, **options: str) -> None:
        code, log = self.probe(**options)
        self.assertEqual(code, 0, log)
        self.assertEqual(
            self.outputs(),
            {
                "needs_bump": "false",
                "main_sha": MAIN_SHA,
                "reconcile_action": action,
                "reconcile_pr": "7",
                "reconcile_head_sha": sha,
            },
        )

    def test_new_release_needs_bump(self) -> None:
        self.assert_bumps()
        self.assert_bumps(event="workflow_dispatch")
        for request in self.github.requests:
            self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")

    def test_current_release_still_reconciles_held_pr_and_detects_orphans(self) -> None:
        self.github.latest = OLD_TAG
        self.assert_skips("already pins")
        self.github.add_pull(bw.HELD_BRANCH, HELD_SHA, tag=OLD_TAG, auto_merge="squash")
        self.assert_reconciles("disable-auto", HELD_SHA)
        self.github.pulls.clear()
        self.github.refs = {"main": MAIN_SHA, bw.BUMP_BRANCH: OTHER_SHA}
        self.assert_fails("without an open pull request")

    def test_newer_prerelease_pin_skips_older_latest_and_upgrades_to_stable(self) -> None:
        nightly = "v0.1.19-nightly.20261230.7045"
        self.pin.write_text(json.dumps(make_pin(nightly)))
        self.github.latest = "v0.1.18"
        self.github.releases["v0.1.18"] = make_release("v0.1.18")
        self.assert_skips("pins newer release")
        self.assert_bumps(tag="v0.1.18", event="workflow_dispatch", input_tag="v0.1.18")
        self.github.latest = "v0.1.19"
        self.github.releases["v0.1.19"] = make_release("v0.1.19")
        self.assert_bumps(tag="v0.1.19")

    def test_input_tag_selects_the_release(self) -> None:
        self.github.releases["v2.0.0+a.1"] = make_release("v2.0.0+a.1")
        self.assert_bumps(tag="v2.0.0+a.1", event="workflow_dispatch", input_tag="v2.0.0+a.1")
        self.github.releases["v3.0.0"] = make_release(NEW_TAG)
        self.assert_fails("GitHub returned", event="workflow_dispatch", input_tag="v3.0.0")
        self.assert_fails("HTTP 404", event="workflow_dispatch", input_tag="v4.0.0")

    def test_invalid_inputs_fail_before_any_request(self) -> None:
        for options in (
            {"repository": "octo"},
            {"repository": "octo/../x"},
            {"main_sha": "main"},
            {"main_sha": MAIN_SHA + "\n"},
            {"input_tag": "../latest"},
            {"input_tag": "v1\n"},
            {"input_tag": "-x"},
            {"event": "push"},
        ):
            with self.subTest(options=options):
                self.assert_fails("error:", **options)
        self.assertEqual(self.github.requests, [])

    def test_off_main_dispatch_fails_immediately(self) -> None:
        self.assert_fails(
            "run this workflow from main", event="workflow_dispatch", github_ref="refs/heads/topic"
        )
        self.assertEqual(self.github.requests, [])

    def test_draft_and_unsafe_releases_fail(self) -> None:
        self.github.releases[NEW_TAG]["draft"] = True
        self.assert_fails("draft")
        self.github.releases[NEW_TAG] = make_release(NEW_TAG) | {"tag_name": "v1\ninjected=true"}
        self.assert_fails("invalid upstream release tag")
        self.github.releases[NEW_TAG] = make_release(NEW_TAG)
        self.github.releases[NEW_TAG]["assets"][0]["browser_download_url"] = "http://example.com/a"
        self.assert_fails("non-HTTPS")

    def test_partial_assets_wait_on_schedule_and_then_fail(self) -> None:
        for change in ("missing", "uploading"):
            for age, waits in ((60, True), (1790, True), (1810, False), (-3600, False)):
                with self.subTest(change=change, age=age):
                    release = make_release(NEW_TAG, stamp(age))
                    if change == "missing":
                        release["assets"].pop()
                    else:
                        release["assets"][-1]["state"] = "starter"
                    self.github.releases[NEW_TAG] = release
                    if waits:
                        self.assert_skips("waiting")
                    else:
                        self.assert_fails("has not uploaded")
                    self.assert_fails("has not uploaded", event="workflow_dispatch")

    def test_partial_assets_without_a_valid_date_fail(self) -> None:
        release = make_release(NEW_TAG)
        release["assets"].pop()
        for published, created, waits in (
            (None, stamp(60), True),
            (None, None, False),
            ("soon", stamp(60), False),
        ):
            with self.subTest(published=published, created=created):
                release |= {"published_at": published, "created_at": created}
                self.github.releases[NEW_TAG] = release
                if waits:
                    self.assert_skips("waiting")
                else:
                    self.assert_fails("has not uploaded")

    def test_republished_tag_with_new_digest_is_detected(self) -> None:
        self.github.latest = OLD_TAG
        self.github.releases[OLD_TAG] = make_release(OLD_TAG, salt="rebuilt")
        self.assert_bumps(tag=OLD_TAG)

    def test_republished_tag_with_new_date_or_url_is_detected(self) -> None:
        self.github.latest = OLD_TAG
        self.github.releases[OLD_TAG] = make_release(OLD_TAG, "2026-02-02T00:00:00Z")
        self.assert_bumps(tag=OLD_TAG)
        release = make_release(OLD_TAG)
        release["assets"][0]["browser_download_url"] += "?v=2"
        self.github.releases[OLD_TAG] = release
        self.assert_bumps(tag=OLD_TAG)

    def test_absent_asset_digest_does_not_force_a_bump(self) -> None:
        self.github.latest = OLD_TAG
        for asset in self.github.releases[OLD_TAG]["assets"]:
            asset["digest"] = None
        self.assert_skips("already pins")

    def test_manual_second_commit_is_left_untouched(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG, auto_merge="squash")
        self.github.push_manual_commit(pull, OTHER_SHA)
        self.assert_skips("has 2 commits")
        self.assert_fails("refusing to overwrite", event="workflow_dispatch")

    def test_extra_file_is_left_untouched(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        for entry in (
            {"filename": "README.md"},
            {"filename": bw.PIN, "previous_filename": "tools/bump_workflow.py"},
        ):
            with self.subTest(entry=entry):
                self.github.files[7] = [{"filename": bw.FACTS}, entry]
                self.assert_skips("outside the bump allowlist")
                self.assert_fails("refusing to overwrite", event="workflow_dispatch")

    def test_human_pull_request_is_left_untouched(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG, login="human", kind="User")
        self.assert_skips("not a bot")
        self.assert_fails("refusing to overwrite", event="workflow_dispatch")

    def test_every_commit_identity_check_is_required(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        original = copy.deepcopy(self.github.commits[7][0])
        for change in (
            {"author": None},
            {"author": {"login": BOT, "type": "User"}},
            {"author": {"login": "other[bot]", "type": "Bot"}},
            {"committer": None},
            {"committer": {"login": BOT}},
            {"commit": {"verification": {"verified": False}}},
        ):
            with self.subTest(change=change):
                self.github.commits[7] = [original | change]
                self.assert_skips("refusing to overwrite")
        self.github.commits[7] = [original]
        for files in ([], [{"filename": bw.PIN}] * 100):
            with self.subTest(files=len(files)):
                self.github.files[7] = files
                self.assert_skips("refusing to overwrite")

    def test_other_base_is_left_untouched(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG, base="release")
        self.assert_skips("base branch is 'release'")
        self.assert_fails("refusing to overwrite", event="workflow_dispatch")

    def test_fork_pull_requests_are_ignored(self) -> None:
        for number, branch in ((8, bw.BUMP_BRANCH), (9, bw.HELD_BRANCH)):
            self.github.add_pull(
                branch, OTHER_SHA, number=number, head_repo="octo/fork", auto_merge="squash"
            )
        self.assert_bumps()
        self.assert_bumps(event="workflow_dispatch")
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        self.assert_bumps(expected_head=BUMP_SHA)

    def test_deleted_forks_and_other_branches_are_ignored(self) -> None:
        route = self.github.route
        for ref, repo in ((bw.BUMP_BRANCH, None), ("topic", {"full_name": REPOSITORY})):
            with self.subTest(ref=ref):
                listed = [{"head": {"ref": ref, "repo": repo}}]
                self.github.route = lambda path, query, listed=listed: (
                    listed if path.endswith("/pulls") else route(path, query)
                )
                self.assert_bumps()

    def test_orphaned_branches_fail_closed(self) -> None:
        for branch in (bw.BUMP_BRANCH, bw.HELD_BRANCH):
            for event in ("schedule", "workflow_dispatch"):
                with self.subTest(branch=branch, event=event):
                    self.github.refs = {"main": MAIN_SHA, branch: OTHER_SHA}
                    self.assert_fails("without an open pull request", event=event)

    def test_ambiguous_pull_requests_fail_closed(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, number=8, base="release")
        self.assert_fails("more than one open pull request")

    def test_full_page_of_pull_requests_fails_closed(self) -> None:
        for number in range(100, 200):
            self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, number=number, head_repo="octo/fork")
        self.assert_fails("too many open pull requests")

    def test_branch_that_moves_during_inspection_fails_closed(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        self.github.refs[bw.BUMP_BRANCH] = OTHER_SHA
        self.assert_fails("changed during inspection")
        self.github.refs[bw.BUMP_BRANCH] = BUMP_SHA
        self.github.commits[7][0]["sha"] = OTHER_SHA
        self.assert_fails("changed during inspection")

    def test_api_errors_fail_closed(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        failures = (403, 429, 500, 502, urllib.error.URLError("down"), TimeoutError("slow"))
        for fragment in (
            "/releases/latest",
            f"head=octo:{bw.HELD_BRANCH}",
            f"head=octo:{bw.BUMP_BRANCH}&",
            f"/git/ref/heads/{bw.HELD_BRANCH}",
            f"/git/ref/heads/{bw.BUMP_BRANCH}",
            "/pulls/7/commits",
            "/pulls/7/files",
            "/contents/",
        ):
            for failure in failures:
                for event in ("schedule", "workflow_dispatch"):
                    with self.subTest(fragment=fragment, failure=failure, event=event):
                        self.github.failures = {fragment: failure}
                        self.assert_fails("failed", event=event)
        self.github.failures = {}
        self.assert_bumps(expected_head=BUMP_SHA)

    def test_missing_resources_other_than_refs_fail_closed(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        for fragment in ("/pulls?", "/pulls/7/commits", "/pulls/7/files", "/contents/"):
            with self.subTest(fragment=fragment):
                self.github.failures = {fragment: 404}
                self.assert_fails("HTTP 404")

    def test_malformed_responses_fail_closed(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        route = self.github.route
        for suffix in ("/pulls", "/commits", "/files", f"/heads/{bw.HELD_BRANCH}", bw.PIN, "latest"):
            for body in (b"{", b"{}", b'"text"', b"null"):
                with self.subTest(suffix=suffix, body=body):
                    self.github.route = lambda path, query, suffix=suffix, body=body: (
                        body if path.endswith(suffix) else route(path, query)
                    )
                    self.assert_fails("error:")

    def test_invalid_pin_in_bot_pull_request_fails_closed(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        for pin in (b"not json", b"[]"):
            with self.subTest(pin=pin):
                self.github.pins[BUMP_SHA] = pin
                self.assert_fails("JSON")

    def test_matching_bot_pull_request_with_squash_is_done(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, auto_merge="squash")
        self.assert_skips("already bumps")
        self.assert_skips("already bumps", event="workflow_dispatch")

    def test_matching_bot_pull_request_without_squash_is_reconciled(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        self.assert_reconciles("enable-squash", BUMP_SHA)
        pull["auto_merge"] = {"merge_method": "merge"}
        self.assert_reconciles("enable-squash", BUMP_SHA, event="workflow_dispatch")

    def test_stale_bot_pull_request_records_its_head(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, auto_merge="squash")
        self.github.releases[NEWER_TAG] = make_release(NEWER_TAG)
        self.github.latest = NEWER_TAG
        self.assert_bumps(tag=NEWER_TAG, expected_head=BUMP_SHA)

    def test_bot_pull_request_with_republished_assets_is_stale(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, auto_merge="squash")
        self.github.releases[NEW_TAG] = make_release(NEW_TAG, salt="rebuilt")
        self.assert_bumps(expected_head=BUMP_SHA)

    def test_held_pull_request_with_auto_merge_is_disabled_first(self) -> None:
        self.github.add_pull(bw.HELD_BRANCH, HELD_SHA, auto_merge="squash")
        self.github.refs[bw.BUMP_BRANCH] = OTHER_SHA
        self.assert_reconciles("disable-auto", HELD_SHA)
        self.assert_reconciles("disable-auto", HELD_SHA, event="workflow_dispatch")

    def test_held_pull_request_blocks_newer_releases(self) -> None:
        self.github.add_pull(bw.HELD_BRANCH, HELD_SHA)
        self.github.releases[NEWER_TAG] = make_release(NEWER_TAG)
        for latest in (NEW_TAG, NEWER_TAG):
            with self.subTest(latest=latest):
                self.github.latest = latest
                self.assert_skips("held pull request #7")
                self.assert_fails("resolved first", event="workflow_dispatch")


class TransportTests(unittest.TestCase):
    def open_with(self, code: int, headers: dict[str, str]) -> None:
        class Response(io.BytesIO):
            msg = "response"

            def info(self) -> email.message.Message:
                message = email.message.Message()
                for key, value in headers.items():
                    message[key] = value
                return message

        class Transport(urllib.request.BaseHandler):
            def https_open(self, request: urllib.request.Request) -> Response:
                response = Response(b"{}")
                response.status = response.code = code
                response.url = request.full_url
                return response

        bw.https_opener(Transport()).open("https://api.github.com/x", timeout=1).close()

    def test_success_passes_through(self) -> None:
        self.open_with(200, {})

    def test_redirects_are_refused(self) -> None:
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code), self.assertRaisesRegex(bw.BumpError, "refusing"):
                self.open_with(code, {"Location": "https://example.com/elsewhere"})

    def test_redirect_without_location_is_an_error(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.open_with(302, {})
        caught.exception.close()

    def test_plain_http_is_unreachable(self) -> None:
        with self.assertRaisesRegex(urllib.error.URLError, "unknown url type"):
            bw.https_opener().open("http://api.github.com/x", timeout=1)


class ValidateArtifactTests(BumpTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.dest = self.tmp / "checkout"
        self.artifact = self.tmp / "artifact"
        self.write(self.dest, OLD_TAG)
        environment = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        identity = ("-c", "user.name=test", "-c", "user.email=test@example.com")
        for arguments in (
            ("init", "--quiet"),
            ("add", "."),
            (*identity, "commit", "--quiet", "--message=base"),
        ):
            subprocess.run(["git", "-C", self.dest, *arguments], check=True)
        self.head = bw.checked_out_commit(self.dest)
        self.write(self.artifact, NEW_TAG)

    @staticmethod
    def write(root: pathlib.Path, tag: str) -> None:
        pin = make_pin(tag)
        facts = {
            "sourceRepo": pin["repo"],
            "sourceTag": tag,
            "runtimeVersion": pin["version"],
            "sourceCommit": OTHER_SHA,
            "capabilities": {
                "serverClientSettingsSync": False,
                "pr58867Markers": ["clientSettingsUpdated", "SparseClientSettings"],
            },
            "clientSettings": {
                "a": {"default": True, "type": "boolean"},
                "b": {"default": None, "type": "string|null"},
            },
            "desktopSettings": {"c": {"default": False, "type": "boolean"}},
            "themes": {"cssHooks": ["a", "b"]},
        }
        documents = {bw.PIN: pin, bw.FACTS: facts} | {name: {"tag": tag} for name in bw.EXAMPLES}
        for name, document in documents.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(json.dumps(document))
        (root / bw.CODEC).write_text(f"export const tag = {json.dumps(tag)};\n")

    def snapshot(self) -> dict[str, bytes]:
        return {name: (self.dest / name).read_bytes() for name in bw.ALLOWLIST}

    def validate(self, **overrides: str) -> tuple[int, str]:
        options = {
            "artifact-dir": str(self.artifact),
            "dest-dir": str(self.dest),
            "tag": NEW_TAG,
            "hold": "false",
            "expected-main-sha": self.head,
            "github-output": str(self.output),
        }
        options.update({key.replace("_", "-"): value for key, value in overrides.items()})
        return self.invoke(
            "validate-artifact", *(f"--{key}={value}" for key, value in options.items())
        )

    def assert_rejects(self, text: str, **options: str) -> None:
        before = self.snapshot()
        code, log = self.validate(**options)
        self.assertEqual((code, self.outputs()), (1, {}), log)
        self.assertIn(text, log)
        self.assertEqual(self.snapshot(), before)

    def edit(self, name: str, **changes: object) -> None:
        path = self.artifact / name
        path.write_text(json.dumps(json.loads(path.read_text()) | changes))

    def test_valid_artifact_is_applied(self) -> None:
        for hold, branch in (("false", bw.BUMP_BRANCH), ("true", bw.HELD_BRANCH)):
            with self.subTest(hold=hold):
                self.write(self.artifact, NEW_TAG)
                expected = {name: (self.artifact / name).read_bytes() for name in bw.ALLOWLIST}
                self.output.unlink(missing_ok=True)
                code, log = self.validate(hold=hold)
                self.assertEqual((code, self.outputs()), (0, {"branch": branch}), log)
                self.assertEqual(self.snapshot(), expected)
                self.assertFalse(self.artifact.exists())

    def test_committed_release_files_are_valid(self) -> None:
        for name in bw.ALLOWLIST:
            shutil.copyfile(REPO_ROOT / name, self.artifact / name)
        pin = json.loads((REPO_ROOT / bw.PIN).read_text())
        (self.dest / bw.PIN).write_text(json.dumps({"repo": pin["repo"]}))
        shutil.copyfile(REPO_ROOT / bw.FACTS, self.dest / bw.FACTS)
        code, log = self.validate(tag=pin["tag"])
        self.assertEqual(code, 0, log)

    def test_new_setting_without_a_default_needs_no_hold(self) -> None:
        settings = json.loads((self.artifact / bw.FACTS).read_text())["clientSettings"]
        added = {"hasDefault": False, "type": "string"}
        self.edit(bw.FACTS, clientSettings=settings | {"added": added})
        code, log = self.validate(hold="false")
        self.assertEqual((code, self.outputs()), (0, {"branch": bw.BUMP_BRANCH}), log)

    def test_unheld_capability_transition_or_degradation_is_rejected(self) -> None:
        cases = [
            (
                "serverClientSettingsSync changed",
                {
                    "capabilities": {
                        "serverClientSettingsSync": True,
                        "pr58867Markers": ["clientSettingsUpdated", "SparseClientSettings"],
                    }
                },
            ),
            (
                "pr58867Markers changed",
                {
                    "capabilities": {
                        "serverClientSettingsSync": False,
                        "pr58867Markers": ["clientSettingsUpdated"],
                    }
                },
            ),
            ("clientSettings shrank", {"clientSettings": {}}),
            ("themes.cssHooks shrank", {"themes": {"cssHooks": []}}),
            (
                "clientSettings.a lost its default",
                {
                    "clientSettings": {
                        "a": {"hasDefault": False, "type": "boolean"},
                        "b": {"default": None, "type": "string|null"},
                    }
                },
            ),
            (
                "clientSettings.b lost its default",
                {"clientSettings": {"a": {"default": True, "type": "boolean"}, "b": None}},
            ),
            (
                "desktopSettings.c lost its default",
                {"desktopSettings": {"c": {"type": "boolean"}}},
            ),
        ]
        for text, change in cases:
            with self.subTest(change=change):
                self.output.unlink(missing_ok=True)
                self.write(self.dest, OLD_TAG)
                self.write(self.artifact, NEW_TAG)
                self.edit(bw.FACTS, **change)
                self.assert_rejects(text, hold="false")
                self.output.unlink(missing_ok=True)
                code, log = self.validate(hold="true")
                self.assertEqual((code, self.outputs()), (0, {"branch": bw.HELD_BRANCH}), log)

    def test_encoded_tag_in_asset_url_is_valid(self) -> None:
        tag = "v1.1.0+build.2"
        self.write(self.artifact, tag)
        pin = make_pin(tag)
        for entry in pin["platforms"].values():
            entry["url"] = entry["url"].replace("+", "%2B")
        self.edit(bw.PIN, **pin)
        code, log = self.validate(tag=tag)
        self.assertEqual(code, 0, log)

    def test_invalid_hold_and_tag_are_rejected(self) -> None:
        for hold in ("", "True", "yes", "false\nbranch=main"):
            with self.subTest(hold=hold):
                self.assert_rejects("hold must be true or false", hold=hold)
        self.assert_rejects("invalid release tag", tag="../v1")

    def test_moved_main_is_rejected(self) -> None:
        self.assert_rejects("the bump was built on main", expected_main_sha=MAIN_SHA)
        self.assert_rejects("invalid main commit", expected_main_sha="")

    def test_unexpected_and_missing_files_are_rejected(self) -> None:
        extra = self.artifact / "tools" / "bump_workflow.py"
        extra.parent.mkdir()
        extra.write_text("")
        self.assert_rejects("unexpected=['tools/bump_workflow.py']")
        extra.unlink()
        (self.artifact / bw.CODEC).unlink()
        self.assert_rejects(f"missing=['{bw.CODEC}']")

    def test_artifact_symlinks_and_special_files_are_rejected(self) -> None:
        codec = self.artifact / bw.CODEC
        codec.unlink()
        codec.symlink_to("/etc/hostname")
        self.assert_rejects("contains a symlink")
        codec.unlink()
        os.mkfifo(codec)
        self.assert_rejects("non-regular file")
        codec.unlink()
        shutil.move(self.artifact / "releases", self.tmp / "releases")
        (self.artifact / "releases").symlink_to(self.tmp / "releases")
        self.assert_rejects("contains a symlink")
        link = self.tmp / "link"
        link.symlink_to(self.artifact)
        self.assert_rejects("not a real directory", artifact_dir=str(link))
        self.assert_rejects("not a real directory", artifact_dir=str(self.tmp / "absent"))

    def test_destination_symlinks_are_rejected(self) -> None:
        outside = self.tmp / "outside.mjs"
        outside.write_text("outside")
        codec = self.dest / bw.CODEC
        codec.unlink()
        codec.symlink_to(outside)
        self.assert_rejects("symlink or non-regular file")
        self.assertEqual(outside.read_text(), "outside")
        codec.unlink()
        codec.write_text("codec")
        shutil.move(self.dest / "manifest", self.tmp / "manifest")
        (self.dest / "manifest").symlink_to(self.tmp / "manifest")
        self.assert_rejects("symlink or non-directory")

    def test_pin_mismatches_are_rejected(self) -> None:
        good = make_pin(NEW_TAG)
        cases = [
            ("not v1.1.0", {"tag": OLD_TAG}),
            ("does not match", {"version": "1.0.0"}),
            ("invalid releases/upstream.json repo", {"repo": "upstream"}),
            ("but main pins", {"repo": "attacker/t3code"}),
            ("must pin exactly", {"platforms": {}}),
            ("must pin exactly", {"platforms": good["platforms"] | {"extra": {}}}),
        ]
        for text, change in (
            ("asset is not", {"asset": ""}),
            ("url is not", {"url": "http://github.com/a"}),
            ("url is not", {"url": "https://example.com/t3.tar.gz"}),
            ("sha256", {"sha256": "A" * 64}),
            ("does not encode", {"hash": "sha256-AAAA"}),
        ):
            platforms = copy.deepcopy(good["platforms"])
            platforms["x86_64-linux"] |= change
            cases.append((text, {"platforms": platforms}))
        for text, change in cases:
            with self.subTest(change=change):
                self.write(self.artifact, NEW_TAG)
                self.edit(bw.PIN, **change)
                self.assert_rejects(text)

    def test_facts_mismatches_are_rejected(self) -> None:
        for text, change in (
            ("sourceRepo", {"sourceRepo": "attacker/t3code"}),
            ("sourceTag", {"sourceTag": OLD_TAG}),
            ("runtimeVersion", {"runtimeVersion": "1.0.0"}),
            ("sourceCommit", {"sourceCommit": "HEAD"}),
            ("serverClientSettingsSync", {"capabilities": {"serverClientSettingsSync": "no"}}),
            ("serverClientSettingsSync", {"capabilities": {}}),
        ):
            with self.subTest(change=change):
                self.write(self.artifact, NEW_TAG)
                self.edit(bw.FACTS, **change)
                self.assert_rejects(text)

    def test_malformed_payloads_are_rejected(self) -> None:
        for name, data, text in (
            (bw.CODEC, b"\xff\xfe", "UTF-8"),
            (bw.CODEC, b" \n", "empty"),
            (bw.PIN, b"[]", "not a JSON object"),
            (bw.FACTS, b"{", "not valid JSON"),
            (bw.EXAMPLES[0], b"null", "not a JSON object"),
            (bw.EXAMPLES[1], b"", "not valid JSON"),
        ):
            with self.subTest(name=name, data=data):
                self.write(self.artifact, NEW_TAG)
                (self.artifact / name).write_bytes(data)
                self.assert_rejects(text)


class PrePublishTests(BumpTestCase):
    def check(
        self, target: str = bw.BUMP_BRANCH, expected_head: str = "", main_sha: str = MAIN_SHA
    ) -> tuple[int, str]:
        return self.invoke(
            "pre-publish",
            f"--repository={REPOSITORY}",
            f"--target-branch={target}",
            f"--expected-main-sha={main_sha}",
            f"--expected-bump-head-sha={expected_head}",
        )

    def assert_aborts(self, text: str, **options: str) -> None:
        code, log = self.check(**options)
        self.assertEqual(code, 1, log)
        self.assertIn(text, log)

    def assert_passes(self, **options: str) -> None:
        code, log = self.check(**options)
        self.assertEqual(code, 0, log)

    def test_first_bump_passes(self) -> None:
        self.assert_passes()
        self.assert_passes(target=bw.HELD_BRANCH)

    def test_unchanged_bot_pull_request_passes(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        self.assert_passes(expected_head=BUMP_SHA)
        self.assert_passes(target=bw.HELD_BRANCH, expected_head=BUMP_SHA)
        self.assert_passes(target=bw.HELD_BRANCH)

    def test_head_mismatch_aborts(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        self.assert_aborts("changed during the bump", expected_head=OTHER_SHA)
        self.assert_aborts("changed during the bump", expected_head="")

    def test_vanished_pull_request_aborts(self) -> None:
        self.assert_aborts("changed during the bump", expected_head=BUMP_SHA)

    def test_manual_commit_during_the_bump_aborts_every_target(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, tag=OLD_TAG)
        self.github.push_manual_commit(pull, OTHER_SHA)
        for target in (bw.BUMP_BRANCH, bw.HELD_BRANCH):
            for expected in (BUMP_SHA, OTHER_SHA):
                with self.subTest(target=target, expected=expected):
                    self.assert_aborts("was modified", target=target, expected_head=expected)

    def test_moved_main_aborts(self) -> None:
        self.github.refs["main"] = OTHER_SHA
        self.assert_aborts("main moved")
        self.github.refs.pop("main")
        self.assert_aborts("main moved")

    def test_open_held_pull_request_aborts(self) -> None:
        self.github.add_pull(bw.HELD_BRANCH, HELD_SHA)
        self.assert_aborts("held pull request #7")
        self.assert_aborts("held pull request #7", target=bw.HELD_BRANCH)

    def test_orphaned_refs_abort(self) -> None:
        for branch in (bw.BUMP_BRANCH, bw.HELD_BRANCH):
            for target in (bw.BUMP_BRANCH, bw.HELD_BRANCH):
                with self.subTest(branch=branch, target=target):
                    self.github.refs = {"main": MAIN_SHA, branch: OTHER_SHA}
                    self.assert_aborts("without an open pull request", target=target)

    def test_api_errors_abort(self) -> None:
        for fragment in ("/git/ref/heads/main", "/pulls?", f"/git/ref/heads/{bw.HELD_BRANCH}"):
            with self.subTest(fragment=fragment):
                self.github.failures = {fragment: 500}
                self.assert_aborts("HTTP 500")

    def test_missing_token_aborts(self) -> None:
        with mock.patch.dict(os.environ, {"GH_TOKEN": ""}):
            self.assert_aborts("GH_TOKEN is not set")
        self.assertEqual(self.github.requests, [])


class ReconcileAutoMergeTests(BumpTestCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.object(bw.subprocess, "run", self.github.run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def reconcile(
        self, mode: str, sha: str, *flags: str, number: str = "7"
    ) -> tuple[int, str]:
        return self.invoke(
            "reconcile-auto-merge",
            f"--repository={REPOSITORY}",
            f"--pr-number={number}",
            f"--mode={mode}",
            f"--expected-head-sha={sha}",
            *flags,
        )

    def assert_reconciles(self, calls: list[list[str]], *arguments: str) -> None:
        code, log = self.reconcile(*arguments)
        self.assertEqual(code, 0, log)
        self.assertEqual(self.github.gh_calls, calls)

    def assert_rejects(self, text: str, *arguments: str, calls: int = 0, number: str = "7") -> None:
        code, log = self.reconcile(*arguments, number=number)
        self.assertEqual(code, 1, log)
        self.assertIn(text, log)
        self.assertEqual(len(self.github.gh_calls), calls)

    SQUASH = ["--auto", "--squash", "--match-head-commit", BUMP_SHA, "7"]
    DISABLE = ["--disable-auto", "7"]

    def test_enables_squash_for_the_expected_head(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        self.assert_reconciles([self.SQUASH], "enable-squash", BUMP_SHA, "--require-pure-bot")
        self.assertEqual(pull["auto_merge"], {"merge_method": "squash"})

    def test_replaces_another_merge_method(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, auto_merge="merge")
        self.assert_reconciles([self.DISABLE, self.SQUASH], "enable-squash", BUMP_SHA)

    def test_existing_squash_needs_no_change(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, auto_merge="SQUASH")
        self.assert_reconciles([], "enable-squash", BUMP_SHA)

    def test_merged_pull_request_with_matching_head_succeeds(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        pull.update(state="closed", merged=True)
        self.assert_reconciles([], "enable-squash", BUMP_SHA)
        self.assert_rejects("did not reach", "enable-squash", OTHER_SHA)

    def test_immediate_merge_succeeds(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        self.github.merge_immediately = True
        self.assert_reconciles([self.SQUASH], "enable-squash", BUMP_SHA)

    def test_disables_auto_merge_on_held_pull_request(self) -> None:
        pull = self.github.add_pull(bw.HELD_BRANCH, HELD_SHA, auto_merge="squash")
        self.assert_reconciles([self.DISABLE], "disable-auto", HELD_SHA)
        self.assertIsNone(pull["auto_merge"])

    def test_held_pull_request_without_auto_merge_needs_no_change(self) -> None:
        self.github.add_pull(bw.HELD_BRANCH, HELD_SHA)
        self.assert_reconciles([], "disable-auto", HELD_SHA)

    def test_closed_pull_requests_are_rejected(self) -> None:
        for mode, branch, sha in (
            ("enable-squash", bw.BUMP_BRANCH, BUMP_SHA),
            ("disable-auto", bw.HELD_BRANCH, HELD_SHA),
        ):
            with self.subTest(mode=mode):
                self.github.pulls.clear()
                self.github.add_pull(branch, sha)["state"] = "closed"
                self.assert_rejects("is closed, not open", mode, sha)

    def test_unapplied_changes_fail_read_back(self) -> None:
        self.github.gh_applies = False
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        self.assert_rejects("did not reach enable-squash", "enable-squash", BUMP_SHA, calls=1)
        self.github.gh_calls.clear()
        self.github.add_pull(bw.HELD_BRANCH, HELD_SHA, number=8, auto_merge="squash")
        self.assert_rejects(
            "did not reach disable-auto", "disable-auto", HELD_SHA, calls=1, number="8"
        )

    def test_head_that_moves_after_the_merge_call_is_rejected(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        run = self.github.run

        def run_then_push(argv: list[str], **options: object) -> subprocess.CompletedProcess:
            result = run(argv, **options)
            pull["head"]["sha"] = OTHER_SHA
            return result

        with mock.patch.object(bw.subprocess, "run", run_then_push):
            self.assert_rejects("did not reach enable-squash", "enable-squash", BUMP_SHA, calls=1)

    def test_lagging_head_is_polled(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, auto_merge="squash")
        pull["head"]["sha"] = OTHER_SHA

        def catch_up(_: float) -> None:
            pull["head"]["sha"] = BUMP_SHA

        with mock.patch.object(bw.time, "sleep", catch_up):
            self.assert_reconciles([], "enable-squash", BUMP_SHA)

    def test_gh_failure_is_reported(self) -> None:
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        for error in (
            subprocess.CalledProcessError(1, ["gh"]),
            subprocess.TimeoutExpired(["gh"], 1),
            FileNotFoundError("gh"),
        ):
            with (
                self.subTest(error=error),
                mock.patch.object(bw.subprocess, "run", side_effect=error),
            ):
                self.assert_rejects("gh failed", "enable-squash", BUMP_SHA)

    def test_unexpected_pull_requests_are_rejected(self) -> None:
        for text, options in (
            ("does not come from", {"head_repo": "octo/fork"}),
            ("not chore/bump-t3 into main", {"base": "release"}),
        ):
            with self.subTest(options=options):
                self.github.pulls.clear()
                self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, **options)
                self.assert_rejects(text, "enable-squash", BUMP_SHA)
        self.github.pulls.clear()
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        self.assert_rejects("did not reach", "enable-squash", OTHER_SHA)
        self.assert_rejects("not chore/bump-t3-held into main", "disable-auto", BUMP_SHA)
        self.assert_rejects("HTTP 404", "enable-squash", BUMP_SHA, number="8")
        for number in ("", "0", "7 --admin"):
            with self.subTest(number=number):
                self.assert_rejects(
                    "invalid pull request number", "enable-squash", BUMP_SHA, number=number
                )

    def test_modified_pull_request_fails_the_purity_check(self) -> None:
        pull = self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA)
        self.github.push_manual_commit(pull, OTHER_SHA)
        self.assert_rejects("was modified", "enable-squash", OTHER_SHA, "--require-pure-bot")
        self.github.pulls.clear()
        self.github.add_pull(bw.BUMP_BRANCH, BUMP_SHA, login="human", kind="User")
        self.assert_rejects("was modified", "enable-squash", BUMP_SHA, "--require-pure-bot")


if __name__ == "__main__":
    unittest.main()
