"""Offline tests for scripts/t3_bump.py. No test touches the network."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
PIN_PATH = REPO_ROOT / "releases" / "upstream.json"


def _load_module():
    spec = importlib.util.spec_from_file_location("t3_bump", REPO_ROOT / "scripts" / "t3_bump.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["t3_bump"] = module
    spec.loader.exec_module(module)
    return module


t3_bump = _load_module()

API = "https://api.github.com"

# Real pingdotgg/t3code v0.1.16 digests, and their SRI forms as computed
# independently by `nix hash convert --hash-algo sha256 --to sri <hex>`.
REAL_V0116 = {
    "darwin-arm64": (
        "a9cb55a39c98e7d135e966edccc222a08c7ddba23c950e6730a3e045efd714b1",
        "sha256-qctVo5yY59E16WbtzMIioIx926I8lQ5nMKPgRe/XFLE=",
    ),
    "linux-arm64": (
        "44663d582c950774ef9fb1507349d96102dd3e71f5b728a88e20acf67b447c04",
        "sha256-RGY9WCyVB3Tvn7FQc0nZYQLdPnH1tyiojiCs9ntEfAQ=",
    ),
    "linux-x64": (
        "f1ba7ef3a640126cfdffd328e2ddbc3d634aa251189889f10b2242a481d413ca",
        "sha256-8bp+86ZAEmz9/9Mo4t28PWNKolEYmInxCyJCpIHUE8o=",
    ),
}
SYSTEM_FOR_SUFFIX = {"darwin-arm64": "aarch64-darwin", "linux-arm64": "aarch64-linux", "linux-x64": "x86_64-linux"}


def payload(suffix: str) -> bytes:
    """Deterministic fake tarball bytes, larger than one fake stream chunk."""
    return (f"fake tarball for {suffix}\n".encode() * 997)[: 20_000 + len(suffix)]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download_url(repo: str, tag: str, name: str) -> str:
    return f"https://github.com/{repo}/releases/download/{tag}/{name}"


def make_asset(repo: str, tag: str, name: str, *, digest: Any = "auto", data: bytes | None = None) -> dict[str, Any]:
    asset: dict[str, Any] = {
        "name": name,
        "state": "uploaded",
        "browser_download_url": download_url(repo, tag, name),
        "url": f"{API}/repos/{repo}/releases/assets/1",
    }
    if data is not None:
        asset["size"] = len(data)
    if digest == "auto":
        assert data is not None
        asset["digest"] = f"sha256:{sha(data)}"
    elif digest is not None:
        asset["digest"] = digest
    return asset


def make_release(
    repo: str = "pingdotgg/t3code",
    tag: str = "v9.8.7",
    *,
    digests: str = "auto",
    drop: tuple[str, ...] = (),
    published_at: str | None = "2026-12-01T00:00:00Z",
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Return (release JSON, download URL -> bytes) for a synthetic release."""
    version = tag[1:] if tag.startswith("v") else tag
    downloads: dict[str, bytes] = {}
    assets: list[dict[str, Any]] = [
        # Unrelated assets that must be ignored.
        {"name": "SHA256SUMS", "state": "uploaded", "browser_download_url": download_url(repo, tag, "SHA256SUMS"), "digest": "sha256:" + "0" * 64},
        {"name": f"t3-{version}-win32-x64.zip", "state": "uploaded", "browser_download_url": download_url(repo, tag, "w.zip"), "digest": "sha256:" + "1" * 64},
        {"name": f"T3-Code-{version}-arm64.dmg", "state": "uploaded", "browser_download_url": download_url(repo, tag, "d.dmg"), "digest": "sha256:" + "2" * 64},
    ]
    for suffix in ("darwin-arm64", "linux-arm64", "linux-x64"):
        if suffix in drop:
            continue
        name = f"t3-{version}-{suffix}.tar.gz"
        data = payload(suffix)
        downloads[download_url(repo, tag, name)] = data
        assets.append(make_asset(repo, tag, name, digest="auto" if digests == "auto" else None, data=data))
    release: dict[str, Any] = {"tag_name": tag, "draft": False, "prerelease": False, "assets": assets}
    if published_at is not None:
        release["published_at"] = published_at
    return release, downloads


class FakeHttp:
    """Stands in for t3_bump.HttpClient; records every request."""

    def __init__(self, json_responses: dict[str, Any], downloads: dict[str, bytes] | None = None, chunk: int = 4093):
        self.json_responses = json_responses
        self.downloads = downloads or {}
        self.chunk = chunk
        self.json_requests: list[str] = []
        self.stream_requests: list[str] = []

    def get_json(self, url: str) -> Any:
        self.json_requests.append(url)
        if url not in self.json_responses:
            raise t3_bump.BumpError(f"GET {url} failed: HTTP 404 Not Found")
        return json.loads(json.dumps(self.json_responses[url]))

    def stream(self, url: str):
        self.stream_requests.append(url)
        data = self.downloads[url]
        for start in range(0, len(data), self.chunk):
            yield data[start : start + self.chunk]


class BumpTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.output = self.tmp / "releases" / "upstream.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_main(self, argv: list[str], http: FakeHttp) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = t3_bump.main(argv + ["--output", str(self.output)], http=http)
        return code, stderr.getvalue()

    def read_output(self) -> dict[str, Any]:
        return json.loads(self.output.read_text(encoding="utf-8"))


class LatestReleaseTests(BumpTestCase):
    def test_latest_release_uses_api_digest_without_downloading(self) -> None:
        release, _downloads = make_release()
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 0, err)
        self.assertEqual(http.json_requests, [f"{API}/repos/pingdotgg/t3code/releases/latest"])
        self.assertEqual(http.stream_requests, [], "API digests must be trusted without --verify-downloads")
        pin = self.read_output()
        self.assertEqual(pin["repo"], "pingdotgg/t3code")
        self.assertEqual(pin["tag"], "v9.8.7")
        self.assertEqual(pin["version"], "9.8.7")
        self.assertEqual(pin["publishedAt"], "2026-12-01T00:00:00Z")
        self.assertEqual(sorted(pin["platforms"]), ["aarch64-darwin", "aarch64-linux", "x86_64-linux"])
        for suffix, system in SYSTEM_FOR_SUFFIX.items():
            entry = pin["platforms"][system]
            name = f"t3-9.8.7-{suffix}.tar.gz"
            self.assertEqual(entry["asset"], name)
            self.assertEqual(entry["url"], download_url("pingdotgg/t3code", "v9.8.7", name))
            self.assertEqual(entry["sha256"], sha(payload(suffix)))
            self.assertEqual(entry["hash"], t3_bump.hex_to_sri(sha(payload(suffix))))
            self.assertEqual(sorted(entry), ["asset", "hash", "sha256", "url"])

    def test_published_at_is_optional(self) -> None:
        release, _ = make_release(published_at=None)
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 0, err)
        self.assertNotIn("publishedAt", self.read_output())

    def test_draft_release_is_rejected(self) -> None:
        release, _ = make_release()
        release["draft"] = True
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertIn("draft", err)
        self.assertFalse(self.output.exists())

    def test_api_failure_is_reported_cleanly(self) -> None:
        code, err = self.run_main([], FakeHttp({}))
        self.assertEqual(code, 2)
        self.assertIn("HTTP 404", err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(self.output.exists())


class TagAndRepoTests(BumpTestCase):
    def test_specific_tag_on_custom_fork_repo(self) -> None:
        repo, tag = "someone/t3code-fork", "v0.1.16-fork.42"
        release, _ = make_release(repo=repo, tag=tag)
        url = f"{API}/repos/{repo}/releases/tags/{tag}"
        http = FakeHttp({url: release})
        code, err = self.run_main(["--repo", repo, "--tag", tag], http)
        self.assertEqual(code, 0, err)
        self.assertEqual(http.json_requests, [url])
        pin = self.read_output()
        self.assertEqual(pin["repo"], repo)
        self.assertEqual(pin["tag"], tag)
        self.assertEqual(pin["version"], "0.1.16-fork.42")
        self.assertEqual(pin["platforms"]["x86_64-linux"]["asset"], "t3-0.1.16-fork.42-linux-x64.tar.gz")
        self.assertTrue(pin["platforms"]["x86_64-linux"]["url"].startswith(f"https://github.com/{repo}/"))

    def test_tag_without_v_prefix(self) -> None:
        release, _ = make_release(tag="1.2.3")
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/tags/1.2.3": release})
        code, err = self.run_main(["--tag", "1.2.3"], http)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read_output()["version"], "1.2.3")

    def test_api_returning_other_tag_is_rejected(self) -> None:
        release, _ = make_release(tag="v2.0.0")
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/tags/v1.0.0": release})
        code, err = self.run_main(["--tag", "v1.0.0"], http)
        self.assertEqual(code, 2)
        self.assertIn("requested tag 'v1.0.0'", err)

    def test_tag_is_url_quoted(self) -> None:
        self.assertEqual(
            t3_bump.release_api_url("o/r", "v1.0+build/x"),
            f"{API}/repos/o/r/releases/tags/v1.0%2Bbuild%2Fx",
        )

    def test_invalid_repo_is_rejected(self) -> None:
        for repo in ("noslash", "a/b/c", "../x", "a b/c", ""):
            with self.subTest(repo=repo):
                code, err = self.run_main(["--repo", repo], FakeHttp({}))
                self.assertEqual(code, 2)
                self.assertIn("invalid --repo", err)

    def test_parse_version(self) -> None:
        self.assertEqual(t3_bump.parse_version("v0.1.16"), "0.1.16")
        self.assertEqual(t3_bump.parse_version("0.1.16"), "0.1.16")
        self.assertEqual(t3_bump.parse_version("v0.1.16-fork.42"), "0.1.16-fork.42")
        for bad in ("", "v", None, 7, "v/../x"):
            with self.subTest(tag=bad):
                with self.assertRaises(t3_bump.BumpError):
                    t3_bump.parse_version(bad)


class DownloadTests(BumpTestCase):
    def test_missing_digest_falls_back_to_streaming_sha256(self) -> None:
        release, downloads = make_release(digests="none")
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release}, downloads, chunk=1000)
        code, err = self.run_main([], http)
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(http.stream_requests), sorted(downloads))
        pin = self.read_output()
        for suffix, system in SYSTEM_FOR_SUFFIX.items():
            self.assertEqual(pin["platforms"][system]["sha256"], sha(payload(suffix)))
        self.assertIn("no API digest", err)

    def test_mixed_digest_presence_downloads_only_missing(self) -> None:
        release, downloads = make_release()
        linux_x64 = next(a for a in release["assets"] if a["name"].endswith("linux-x64.tar.gz"))
        del linux_x64["digest"]
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release}, downloads)
        code, err = self.run_main([], http)
        self.assertEqual(code, 0, err)
        self.assertEqual(http.stream_requests, [linux_x64["browser_download_url"]])

    def test_verify_downloads_hashes_every_asset(self) -> None:
        release, downloads = make_release()
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release}, downloads)
        code, err = self.run_main(["--verify-downloads"], http)
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(http.stream_requests), sorted(downloads))
        self.assertEqual(self.read_output()["platforms"]["aarch64-linux"]["sha256"], sha(payload("linux-arm64")))

    def test_verify_downloads_detects_digest_mismatch(self) -> None:
        release, downloads = make_release()
        tampered = next(u for u in downloads if u.endswith("darwin-arm64.tar.gz"))
        downloads[tampered] = downloads[tampered][:-1] + b"X"
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release}, downloads)
        code, err = self.run_main(["--verify-downloads"], http)
        self.assertEqual(code, 2)
        self.assertIn("does not match API digest", err)
        self.assertFalse(self.output.exists())

    def test_download_size_mismatch_fails(self) -> None:
        release, downloads = make_release(digests="none")
        url = next(u for u in downloads if u.endswith("linux-arm64.tar.gz"))
        downloads[url] = downloads[url][:-10]
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release}, downloads)
        code, err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertIn("API reports", err)
        self.assertFalse(self.output.exists())

    def test_asset_not_fully_uploaded_fails(self) -> None:
        release, _ = make_release()
        release["assets"][-1]["state"] = "starter"
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertIn("upload state", err)


class FailureTests(BumpTestCase):
    def test_missing_required_platform_asset_fails(self) -> None:
        release, _ = make_release(drop=("linux-arm64",))
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertIn("missing required platform assets", err)
        self.assertIn("aarch64-linux (t3-9.8.7-linux-arm64.tar.gz)", err)
        self.assertNotIn("aarch64-darwin", err)
        self.assertFalse(self.output.exists())

    def test_every_missing_platform_is_listed(self) -> None:
        release, _ = make_release(drop=("darwin-arm64", "linux-x64"))
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertIn("aarch64-darwin", err)
        self.assertIn("x86_64-linux", err)

    def test_asset_for_another_version_does_not_count(self) -> None:
        release, _ = make_release()
        for asset in release["assets"]:
            asset["name"] = asset["name"].replace("t3-9.8.7-linux-x64", "t3-9.8.6-linux-x64")
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertIn("x86_64-linux (t3-9.8.7-linux-x64.tar.gz)", err)

    def test_malformed_digest_fails_without_download_fallback(self) -> None:
        bad_digests = [
            "sha256:" + "g" * 64,
            "sha256:" + "a" * 63,
            "sha256:" + "A" * 64,
            "sha512:" + "a" * 64,
            "a" * 64,
            "sha256:",
            "",
            123,
        ]
        for bad in bad_digests:
            with self.subTest(digest=bad):
                release, downloads = make_release()
                release["assets"][-1]["digest"] = bad
                http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release}, downloads)
                code, err = self.run_main([], http)
                self.assertEqual(code, 2)
                self.assertIn("malformed digest", err)
                self.assertEqual(http.stream_requests, [])
                self.assertFalse(self.output.exists())

    def test_non_https_download_url_fails(self) -> None:
        release, _ = make_release()
        release["assets"][-1]["browser_download_url"] = "http://example.invalid/t3.tar.gz"
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertIn("non-HTTPS", err)

    def test_failure_leaves_existing_pin_untouched(self) -> None:
        self.output.parent.mkdir(parents=True)
        self.output.write_text("previous\n", encoding="utf-8")
        release, _ = make_release(drop=("linux-x64",))
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": release})
        code, _err = self.run_main([], http)
        self.assertEqual(code, 2)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "previous\n")


class CheckModeTests(BumpTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.release, _ = make_release()
        self.http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/latest": self.release})

    def test_check_passes_when_up_to_date(self) -> None:
        code, err = self.run_main([], self.http)
        self.assertEqual(code, 0, err)
        before = self.output.read_bytes()
        mtime = self.output.stat().st_mtime_ns
        code, err = self.run_main(["--check"], self.http)
        self.assertEqual(code, 0, err)
        self.assertIn("up to date", err)
        self.assertEqual(self.output.read_bytes(), before)
        self.assertEqual(self.output.stat().st_mtime_ns, mtime)

    def test_check_fails_when_stale_without_writing(self) -> None:
        code, _ = self.run_main([], self.http)
        self.assertEqual(code, 0)
        pin = self.read_output()
        pin["platforms"]["x86_64-linux"]["sha256"] = "0" * 64
        stale = json.dumps(pin, indent=2, sort_keys=True) + "\n"
        self.output.write_text(stale, encoding="utf-8")
        code, err = self.run_main(["--check"], self.http)
        self.assertEqual(code, 1)
        self.assertIn("is stale", err)
        self.assertIn("-      \"sha256\": \"" + "0" * 64, err)
        self.assertEqual(self.output.read_text(encoding="utf-8"), stale)

    def test_check_detects_formatting_drift(self) -> None:
        code, _ = self.run_main([], self.http)
        self.assertEqual(code, 0)
        self.output.write_text(self.output.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
        code, _ = self.run_main(["--check"], self.http)
        self.assertEqual(code, 1)

    def test_check_fails_when_output_missing(self) -> None:
        code, err = self.run_main(["--check"], self.http)
        self.assertEqual(code, 1)
        self.assertIn("does not exist", err)
        self.assertFalse(self.output.exists())


class DeterminismTests(BumpTestCase):
    def real_release(self) -> dict[str, Any]:
        repo, tag = "pingdotgg/t3code", "v0.1.16"
        assets = [
            make_asset(repo, tag, f"t3-0.1.16-{suffix}.tar.gz", digest=f"sha256:{hex_}")
            for suffix, (hex_, _sri) in REAL_V0116.items()
        ]
        assets.insert(0, {"name": "SHA256SUMS", "state": "uploaded", "browser_download_url": download_url(repo, tag, "SHA256SUMS")})
        return {"tag_name": tag, "published_at": "2026-12-12T12:02:00Z", "draft": False, "assets": assets}

    def test_sri_matches_nix_hash_convert(self) -> None:
        for suffix, (hex_, sri) in REAL_V0116.items():
            with self.subTest(suffix=suffix):
                self.assertEqual(t3_bump.hex_to_sri(hex_), sri)

    def test_hex_to_sri_rejects_bad_input(self) -> None:
        for bad in ("A" * 64, "a" * 63, "z" * 64, ""):
            with self.subTest(value=bad), self.assertRaises(t3_bump.BumpError):
                t3_bump.hex_to_sri(bad)

    def test_generated_pin_matches_v0116_fixture(self) -> None:
        release = self.real_release()
        http = FakeHttp({f"{API}/repos/pingdotgg/t3code/releases/tags/v0.1.16": release})
        code, err = self.run_main(["--tag", "v0.1.16"], http)
        self.assertEqual(code, 0, err)
        pin = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(pin["repo"], "pingdotgg/t3code")
        self.assertEqual(pin["tag"], "v0.1.16")
        self.assertEqual(pin["version"], "0.1.16")
        self.assertEqual(pin["publishedAt"], "2026-12-12T12:02:00Z")
        for suffix, (hex_, sri) in REAL_V0116.items():
            entry = pin["platforms"][SYSTEM_FOR_SUFFIX[suffix]]
            self.assertEqual(entry["sha256"], hex_)
            self.assertEqual(entry["hash"], sri)
            self.assertEqual(entry["asset"], f"t3-0.1.16-{suffix}.tar.gz")

    def test_committed_upstream_json_is_self_consistent_and_passes_check_mode(self) -> None:
        text = PIN_PATH.read_text(encoding="utf-8")
        pin = json.loads(text)
        self.assertTrue(text.endswith("}\n") and not text.endswith("\n\n"))
        self.assertEqual(text, json.dumps(pin, indent=2, sort_keys=True) + "\n")
        repo = pin["repo"]
        tag = pin["tag"]
        version = pin["version"]
        self.assertEqual(version, t3_bump.parse_version(tag))
        assets = []
        for suffix, system in SYSTEM_FOR_SUFFIX.items():
            entry = pin["platforms"][system]
            expected_asset = f"t3-{version}-{suffix}.tar.gz"
            self.assertEqual(entry["asset"], expected_asset)
            self.assertEqual(entry["url"], download_url(repo, tag, expected_asset))
            self.assertEqual(entry["hash"], t3_bump.hex_to_sri(entry["sha256"]))
            assets.append(make_asset(repo, tag, expected_asset, digest=f"sha256:{entry['sha256']}"))
        synthetic_release = {
            "tag_name": tag,
            "published_at": pin.get("publishedAt"),
            "draft": False,
            "assets": assets,
        }
        http = FakeHttp({f"{API}/repos/{repo}/releases/tags/{tag}": synthetic_release})
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = t3_bump.main(["--repo", repo, "--tag", tag, "--check", "--output", str(PIN_PATH)], http=http)
        self.assertEqual(code, 0, stderr.getvalue())

    def test_output_is_independent_of_asset_and_key_order(self) -> None:
        release = self.real_release()
        shuffled = dict(reversed(list(release.items())))
        shuffled["assets"] = [dict(reversed(list(a.items()))) for a in reversed(release["assets"])]
        pins = [
            t3_bump.render(t3_bump.build_pin(r, "pingdotgg/t3code", verify_downloads=False, stream=lambda _u: iter(())))
            for r in (release, shuffled)
        ]
        self.assertEqual(pins[0], pins[1])


class WriteTests(BumpTestCase):
    def test_atomic_write_creates_parents_mode_and_leaves_no_temp_files(self) -> None:
        target = self.tmp / "a" / "b" / "pin.json"
        t3_bump.write_atomic(str(target), "{}\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "{}\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["pin.json"])

    def test_atomic_write_replaces_existing_file(self) -> None:
        target = self.tmp / "pin.json"
        target.write_text("old\n", encoding="utf-8")
        t3_bump.write_atomic(str(target), "new\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "new\n")
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["pin.json"])

    def test_failed_write_cleans_up_temp_file(self) -> None:
        target = self.tmp / "pin.json"
        with mock.patch.object(t3_bump.os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                t3_bump.write_atomic(str(target), "x\n")
        self.assertEqual(list(self.tmp.iterdir()), [])


class HttpClientTests(unittest.TestCase):
    """Checks headers on the real client with urlopen patched out."""

    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()
            return False

    def capture(self, body: bytes):
        requests: list[Any] = []

        def fake_urlopen(request, timeout=None):
            requests.append(request)
            return self._Response(body)

        return requests, mock.patch.object(t3_bump.urllib.request, "urlopen", side_effect=fake_urlopen)

    def test_token_is_sent_to_api_only(self) -> None:
        client = t3_bump.HttpClient(token="tok-123")
        requests, patcher = self.capture(b'{"ok": true}')
        with patcher:
            self.assertEqual(client.get_json(f"{API}/repos/o/r/releases/latest"), {"ok": True})
            data = b"".join(client.stream("https://github.com/o/r/releases/download/v1/t3.tar.gz"))
        self.assertEqual(data, b'{"ok": true}')
        api_req, download_req = requests
        self.assertEqual(api_req.get_header("Authorization"), "Bearer tok-123")
        self.assertEqual(api_req.get_header("Accept"), "application/vnd.github+json")
        self.assertIsNotNone(api_req.get_header("User-agent"))
        self.assertIsNone(download_req.get_header("Authorization"))

    def test_no_token_means_no_authorization_header(self) -> None:
        requests, patcher = self.capture(b"{}")
        with patcher:
            t3_bump.HttpClient(token=None).get_json(f"{API}/repos/o/r/releases/latest")
        self.assertIsNone(requests[0].get_header("Authorization"))

    def test_invalid_json_is_a_bump_error(self) -> None:
        _requests, patcher = self.capture(b"<html>")
        with patcher, self.assertRaises(t3_bump.BumpError):
            t3_bump.HttpClient().get_json(f"{API}/x")

    def test_main_reads_token_from_named_env_var(self) -> None:
        seen: list[Any] = []

        class Recorder:
            def __init__(self, token=None):
                seen.append(token)

            def get_json(self, url):
                raise t3_bump.BumpError("stop")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(t3_bump, "HttpClient", Recorder):
            out = os.path.join(tmp, "pin.json")
            with mock.patch.dict(os.environ, {"MY_GH_TOKEN": "secret-value"}, clear=False):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    code = t3_bump.main(["--github-token-env", "MY_GH_TOKEN", "--output", out])
            self.assertEqual(code, 2)
            self.assertNotIn("secret-value", stderr.getvalue())
            with mock.patch.dict(os.environ, {}, clear=True), contextlib.redirect_stderr(io.StringIO()):
                t3_bump.main(["--output", out])
        self.assertEqual(seen, ["secret-value", None])


if __name__ == "__main__":
    unittest.main()
