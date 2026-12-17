#!/usr/bin/env python3
"""t3-bump: pin a T3 Code GitHub release into ``releases/upstream.json``.

Reads the GitHub Releases API for ``--repo`` (latest release, or ``--tag``),
selects the standalone runtime tarball for every supported Nix system, and
records its URL, hex SHA-256, and Nix SRI hash. The output is deterministic
JSON so ``--check`` can detect a stale pin byte for byte.

Python 3 standard library only.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterable, Iterator, Mapping

DEFAULT_REPO = "pingdotgg/t3code"
DEFAULT_OUTPUT = "releases/upstream.json"
DEFAULT_TOKEN_ENV = "GITHUB_TOKEN"
GITHUB_API = "https://api.github.com"
USER_AGENT = "iced-t3-t3-bump"
HTTP_TIMEOUT_SECONDS = 60
CHUNK_SIZE = 1 << 20

# Nix system -> upstream asset platform suffix (``t3-<version>-<suffix>.tar.gz``).
REQUIRED_PLATFORMS: tuple[tuple[str, str], ...] = (
    ("aarch64-darwin", "darwin-arm64"),
    ("aarch64-linux", "linux-arm64"),
    ("x86_64-linux", "linux-x64"),
)

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

EXIT_OK = 0
EXIT_STALE = 1
EXIT_ERROR = 2


class BumpError(Exception):
    """A user-facing failure; the message is printed without a traceback."""


# --------------------------------------------------------------------------
# HTTP


class HttpClient:
    """Minimal GitHub HTTP client. Tests substitute a fake with the same API.

    The token is sent only to the GitHub API host. Asset downloads go to
    ``github.com`` and redirect to a CDN; urllib forwards request headers
    across redirects, so attaching the token there would leak it.
    """

    def __init__(self, token: str | None = None, timeout: float = HTTP_TIMEOUT_SECONDS):
        self._token = token
        self._timeout = timeout

    def get_json(self, url: str) -> Any:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token and urllib.parse.urlsplit(url).netloc == urllib.parse.urlsplit(GITHUB_API).netloc:
            headers["Authorization"] = f"Bearer {self._token}"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise BumpError(f"GET {url} failed: HTTP {exc.code} {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise BumpError(f"GET {url} failed: {exc.reason}") from None
        try:
            return json.loads(body)
        except ValueError as exc:
            raise BumpError(f"GET {url} returned invalid JSON: {exc}") from None

    def stream(self, url: str) -> Iterator[bytes]:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        return
                    yield chunk
        except urllib.error.HTTPError as exc:
            raise BumpError(f"download {url} failed: HTTP {exc.code} {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise BumpError(f"download {url} failed: {exc.reason}") from None


# --------------------------------------------------------------------------
# Pure helpers


def validate_repo(repo: str) -> str:
    if not _REPO_RE.match(repo) or any(part in (".", "..") for part in repo.split("/")):
        raise BumpError(f"invalid --repo {repo!r}: expected OWNER/NAME")
    return repo


def release_api_url(repo: str, tag: str | None) -> str:
    validate_repo(repo)
    if tag is None:
        return f"{GITHUB_API}/repos/{repo}/releases/latest"
    if not tag:
        raise BumpError("--tag must not be empty")
    return f"{GITHUB_API}/repos/{repo}/releases/tags/{urllib.parse.quote(tag, safe='')}"


def parse_version(tag_name: Any) -> str:
    if not isinstance(tag_name, str) or not tag_name:
        raise BumpError(f"release has no usable tag_name: {tag_name!r}")
    version = tag_name[1:] if tag_name[:1] in ("v", "V") else tag_name
    if not version or not re.match(r"^[0-9A-Za-z][0-9A-Za-z.+_-]*$", version):
        raise BumpError(f"cannot derive a version from tag_name {tag_name!r}")
    return version


def asset_name(version: str, suffix: str) -> str:
    return f"t3-{version}-{suffix}.tar.gz"


def parse_digest(digest: Any, *, asset: str) -> str | None:
    """Return the lowercase hex SHA-256 from a GitHub ``sha256:<hex>`` digest.

    ``None`` means the API did not provide a digest. Any other shape is an
    error: a malformed digest must never be silently replaced by a download.
    """
    if digest is None:
        return None
    if not isinstance(digest, str):
        raise BumpError(f"asset {asset}: malformed digest {digest!r} (expected 'sha256:<64 hex>')")
    algorithm, sep, value = digest.partition(":")
    if not sep or algorithm != "sha256" or not _HEX_SHA256_RE.match(value):
        raise BumpError(f"asset {asset}: malformed digest {digest!r} (expected 'sha256:<64 hex>')")
    return value


def hex_to_sri(hex_digest: str) -> str:
    if not _HEX_SHA256_RE.match(hex_digest):
        raise BumpError(f"not a lowercase hex SHA-256 digest: {hex_digest!r}")
    return "sha256-" + base64.b64encode(binascii.unhexlify(hex_digest)).decode("ascii")


def sha256_of_chunks(chunks: Iterable[bytes]) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    for chunk in chunks:
        hasher.update(chunk)
        size += len(chunk)
    return hasher.hexdigest(), size


def select_assets(release: Mapping[str, Any], version: str) -> dict[str, Mapping[str, Any]]:
    """Map each required Nix system to its release asset, or fail listing every gap."""
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise BumpError("release JSON has no 'assets' list")
    by_name: dict[str, Mapping[str, Any]] = {}
    for asset in assets:
        if isinstance(asset, Mapping) and isinstance(asset.get("name"), str):
            by_name[asset["name"]] = asset
    selected: dict[str, Mapping[str, Any]] = {}
    missing: list[str] = []
    for system, suffix in REQUIRED_PLATFORMS:
        name = asset_name(version, suffix)
        asset = by_name.get(name)
        if asset is None:
            missing.append(f"{system} ({name})")
        else:
            selected[system] = asset
    if missing:
        raise BumpError(
            f"release {release.get('tag_name')!r} is missing required platform assets: " + ", ".join(missing)
        )
    return selected


def _asset_url(asset: Mapping[str, Any]) -> str:
    url = asset.get("browser_download_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise BumpError(f"asset {asset.get('name')}: missing or non-HTTPS browser_download_url {url!r}")
    return url


def resolve_sha256(
    asset: Mapping[str, Any],
    *,
    verify_downloads: bool,
    stream: Callable[[str], Iterable[bytes]],
    log: Callable[[str], None],
) -> str:
    """Return the asset's hex SHA-256 from the API digest or a streamed download."""
    name = str(asset.get("name"))
    url = _asset_url(asset)
    state = asset.get("state", "uploaded")
    if state != "uploaded":
        raise BumpError(f"asset {name}: upload state is {state!r}, expected 'uploaded'")
    api_hex = parse_digest(asset.get("digest"), asset=name)
    if api_hex is not None and not verify_downloads:
        return api_hex
    reason = "verifying" if api_hex is not None else "no API digest; hashing"
    log(f"t3-bump: {reason} {name} by download")
    downloaded_hex, size = sha256_of_chunks(stream(url))
    expected_size = asset.get("size")
    if isinstance(expected_size, int) and expected_size != size:
        raise BumpError(f"asset {name}: downloaded {size} bytes, API reports {expected_size}")
    if api_hex is not None and api_hex != downloaded_hex:
        raise BumpError(f"asset {name}: downloaded SHA-256 {downloaded_hex} does not match API digest {api_hex}")
    return downloaded_hex


def build_pin(
    release: Mapping[str, Any],
    repo: str,
    *,
    verify_downloads: bool,
    stream: Callable[[str], Iterable[bytes]],
    log: Callable[[str], None] = lambda _msg: None,
) -> dict[str, Any]:
    tag = release.get("tag_name")
    version = parse_version(tag)
    if release.get("draft"):
        raise BumpError(f"release {tag!r} is a draft")
    assets = select_assets(release, version)
    platforms: dict[str, dict[str, str]] = {}
    for system, _suffix in REQUIRED_PLATFORMS:
        asset = assets[system]
        hex_digest = resolve_sha256(asset, verify_downloads=verify_downloads, stream=stream, log=log)
        platforms[system] = {
            "asset": str(asset["name"]),
            "hash": hex_to_sri(hex_digest),
            "sha256": hex_digest,
            "url": _asset_url(asset),
        }
    pin: dict[str, Any] = {
        "platforms": platforms,
        "repo": repo,
        "tag": tag,
        "version": version,
    }
    published_at = release.get("published_at")
    if isinstance(published_at, str) and published_at:
        pin["publishedAt"] = published_at
    return pin


def render(pin: Mapping[str, Any]) -> str:
    return json.dumps(pin, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_atomic(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".t3-bump-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def read_existing(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


# --------------------------------------------------------------------------
# CLI


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="t3-bump",
        description="Pin a T3 Code GitHub release (URLs, SHA-256, Nix SRI) into a JSON file.",
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help=f"GitHub OWNER/NAME (default: {DEFAULT_REPO})")
    parser.add_argument("--tag", default=None, help="release tag to pin (default: latest release)")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help=f"output JSON path (default: {DEFAULT_OUTPUT})")
    parser.add_argument(
        "--github-token-env",
        default=DEFAULT_TOKEN_ENV,
        metavar="VAR",
        help=f"environment variable holding a GitHub API token (default: {DEFAULT_TOKEN_ENV}; optional)",
    )
    parser.add_argument(
        "--verify-downloads",
        action="store_true",
        help="download and hash every asset, and require it to match the API digest when one exists",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if --output differs from the generated pin, without writing",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, http: Any = None) -> int:
    args = parse_args(argv)

    def log(message: str) -> None:
        print(message, file=sys.stderr)

    try:
        if http is None:
            token = os.environ.get(args.github_token_env) or None
            http = HttpClient(token=token)
        url = release_api_url(args.repo, args.tag)
        release = http.get_json(url)
        if not isinstance(release, Mapping):
            raise BumpError(f"GET {url} did not return a JSON object")
        if args.tag is not None and release.get("tag_name") != args.tag:
            raise BumpError(f"requested tag {args.tag!r} but API returned {release.get('tag_name')!r}")
        pin = build_pin(release, args.repo, verify_downloads=args.verify_downloads, stream=http.stream, log=log)
        text = render(pin)
        if args.check:
            existing = read_existing(args.output)
            if existing == text:
                log(f"t3-bump: {args.output} is up to date ({args.repo} {pin['tag']})")
                return EXIT_OK
            if existing is None:
                log(f"t3-bump: {args.output} does not exist; expected pin for {args.repo} {pin['tag']}")
            else:
                diff = difflib.unified_diff(
                    existing.splitlines(keepends=True),
                    text.splitlines(keepends=True),
                    fromfile=f"{args.output} (current)",
                    tofile=f"{args.output} (generated)",
                )
                log(f"t3-bump: {args.output} is stale:")
                sys.stderr.writelines(diff)
            return EXIT_STALE
        write_atomic(args.output, text)
        log(f"t3-bump: wrote {args.output} ({args.repo} {pin['tag']})")
        return EXIT_OK
    except BumpError as exc:
        log(f"t3-bump: error: {exc}")
        return EXIT_ERROR
    except OSError as exc:
        log(f"t3-bump: error: {exc}")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
