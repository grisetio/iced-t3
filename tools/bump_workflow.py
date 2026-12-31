#!/usr/bin/env python3
"""Trusted helper for .github/workflows/bump-t3.yml.

Every subcommand runs from the main branch, never from candidate code, and
exits nonzero when GitHub state is unknown, ambiguous, or unexpected.
"""

from __future__ import annotations

import argparse
import base64
import binascii
from dataclasses import dataclass
import datetime
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
BASE = "main"
BUMP_BRANCH = "chore/bump-t3"
HELD_BRANCH = "chore/bump-t3-held"
MODE_BRANCHES = {"enable-squash": BUMP_BRANCH, "disable-auto": HELD_BRANCH}

PIN = "releases/upstream.json"
FACTS = "releases/upstream.facts.json"
CODEC = "releases/upstream.codec.mjs"
EXAMPLES = (
    "manifest/examples/minimal-compiled.json",
    "manifest/examples/full-compiled.json",
)
ALLOWLIST = frozenset({PIN, FACTS, CODEC, *EXAMPLES})

PLATFORMS = {
    "aarch64-darwin": "darwin-arm64",
    "aarch64-linux": "linux-arm64",
    "x86_64-linux": "linux-x64",
}

TAG_RE = re.compile(r"[vV]?[0-9A-Za-z][0-9A-Za-z.+_-]*")
SEMVER_RE = re.compile(
    r"[vV]?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
REPOSITORY_RE = re.compile(r"[0-9A-Za-z_-][0-9A-Za-z._-]*/[0-9A-Za-z_-][0-9A-Za-z._-]*")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

PAGE_SIZE = 100
HTTP_TIMEOUT_SECONDS = 30
COMMAND_TIMEOUT_SECONDS = 120
CLOCK_SKEW_SECONDS = 300
POLL_ATTEMPTS = 5
POLL_DELAY_SECONDS = 2
MISSING = object()


class BumpError(Exception):
    pass


@dataclass(frozen=True)
class Asset:
    url: str
    digest: str


@dataclass(frozen=True)
class Release:
    tag: str
    published: str
    assets: dict[str, Asset]


@dataclass(frozen=True)
class Pull:
    number: int
    state: str
    merged: bool
    head_sha: str
    head_ref: str
    base_ref: str
    author_type: str
    author_login: str
    auto_merge: str | None


def say(message: object) -> None:
    print("bump-workflow: " + " ".join(str(message).split()), file=sys.stderr, flush=True)


def emit(path: str, values: dict[str, str]) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.writelines(f"{key}={value}\n" for key, value in values.items())


def expect_match(pattern: re.Pattern[str], value: object, label: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise BumpError(f"invalid {label}: {value!r}")
    return value


def member(document: object, *keys: str) -> Any:
    for key in keys:
        if not isinstance(document, dict):
            return None
        document = document.get(key)
    return document


def parse_object(data: bytes | str, label: str) -> dict[str, Any]:
    try:
        document = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise BumpError(f"{label} is not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise BumpError(f"{label} is not a JSON object")
    return document


def version_of(tag: str) -> str:
    return tag[1:] if tag[0] in "vV" else tag


def asset_name(version: str, system: str) -> str:
    return f"t3-{version}-{PLATFORMS[system]}.tar.gz"


class RefuseRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise BumpError(f"GET {req.full_url} failed: refusing HTTP {code} redirect")


def https_opener(transport: urllib.request.BaseHandler | None = None) -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    for handler in (
        transport or urllib.request.HTTPSHandler(),
        RefuseRedirects(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.UnknownHandler(),
    ):
        opener.add_handler(handler)
    return opener


def send(request: urllib.request.Request) -> bytes:
    with https_opener().open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return response.read()


class GitHub:
    def __init__(self, repository: str, token: str) -> None:
        self.repository = expect_match(REPOSITORY_RE, repository, "repository")
        self.token = token

    def get(self, path: str, *, missing_ok: bool = False) -> Any:
        url = API + path
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "iced-t3-bump",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            body = send(urllib.request.Request(url, headers=headers))
        except urllib.error.HTTPError as error:
            error.close()
            if missing_ok and error.code == 404:
                return MISSING
            raise BumpError(f"GET {url} failed: HTTP {error.code}") from error
        except (OSError, http.client.HTTPException) as error:
            raise BumpError(f"GET {url} failed: {error}") from error
        try:
            return json.loads(body)
        except (ValueError, RecursionError) as error:
            raise BumpError(f"GET {url} returned invalid JSON") from error

    def get_list(self, path: str) -> list[Any]:
        listed = self.get(path)
        if not isinstance(listed, list):
            raise BumpError(f"GET {API}{path} did not return a list")
        return listed

    def branch_sha(self, branch: str) -> str | None:
        found = self.get(f"/repos/{self.repository}/git/ref/heads/{branch}", missing_ok=True)
        if found is MISSING:
            return None
        if not isinstance(found, dict) or member(found, "ref") != f"refs/heads/{branch}":
            raise BumpError(f"GitHub returned the wrong ref for {branch}")
        return expect_match(COMMIT_RE, member(found, "object", "sha"), f"{branch} commit")

    def read_pull(self, number: int) -> Pull:
        document = self.get(f"/repos/{self.repository}/pulls/{number}")
        if member(document, "number") != number:
            raise BumpError(f"GitHub returned the wrong pull request for #{number}")
        if member(document, "head", "repo", "full_name") != self.repository:
            raise BumpError(f"pull request #{number} does not come from {self.repository}")
        return parse_pull(document)

    def open_pull(self, branch: str) -> Pull | None:
        """Return the open same-repository pull request for a managed branch."""
        owner = self.repository.split("/")[0]
        query = urllib.parse.urlencode(
            {"state": "open", "head": f"{owner}:{branch}", "per_page": PAGE_SIZE}, safe=":/"
        )
        listed = self.get_list(f"/repos/{self.repository}/pulls?{query}")
        if len(listed) >= PAGE_SIZE:
            raise BumpError(f"too many open pull requests for {branch} to inspect safely")
        pulls = [
            parse_pull(item)
            for item in listed
            if member(item, "head", "repo", "full_name") == self.repository
            and member(item, "head", "ref") == branch
        ]
        if len(pulls) > 1:
            numbers = ", ".join(f"#{pull.number}" for pull in pulls)
            raise BumpError(f"more than one open pull request uses {branch}: {numbers}")
        ref_sha = self.branch_sha(branch)
        if not pulls:
            if ref_sha is not None:
                raise BumpError(
                    f"branch {branch} exists at {ref_sha} without an open pull request; "
                    "refusing to overwrite it. Open a pull request for it or delete it"
                )
            return None
        if ref_sha != pulls[0].head_sha:
            raise BumpError(
                f"branch {branch} is at {ref_sha} but pull request #{pulls[0].number} "
                f"is at {pulls[0].head_sha}; it changed during inspection"
            )
        return pulls[0]

    def manual_changes(self, pull: Pull) -> list[str]:
        """List every reason a pull request is not one untouched bot bump commit."""
        problems = []
        if pull.base_ref != BASE:
            problems.append(f"base branch is {pull.base_ref!r}")
        if pull.author_type != "Bot" or not pull.author_login:
            problems.append(f"opened by {pull.author_login!r}, not a bot")

        base = f"/repos/{self.repository}/pulls/{pull.number}"
        commits = self.get_list(f"{base}/commits?per_page={PAGE_SIZE}")
        if len(commits) != 1:
            problems.append(f"has {len(commits)} commits")
        else:
            commit = commits[0]
            if member(commit, "sha") != pull.head_sha:
                raise BumpError(f"pull request #{pull.number} changed during inspection")
            if (
                member(commit, "author", "type") != "Bot"
                or member(commit, "author", "login") != pull.author_login
            ):
                problems.append("commit author is not the bot that opened it")
            if (
                member(commit, "committer", "login") != "web-flow"
                or member(commit, "commit", "verification", "verified") is not True
            ):
                problems.append("commit is not signed by GitHub")

        files = self.get_list(f"{base}/files?per_page={PAGE_SIZE}")
        if not 1 <= len(files) < PAGE_SIZE:
            problems.append(f"changes {len(files)} files")
        touched = {member(item, "filename") for item in files} | {
            member(item, "previous_filename")
            for item in files
            if member(item, "previous_filename") is not None
        }
        extra = sorted(repr(name) for name in touched - ALLOWLIST)
        if extra:
            problems.append(f"changes files outside the bump allowlist: {', '.join(extra)}")
        return problems

    def pin_at(self, commit: str) -> dict[str, Any]:
        document = self.get(f"/repos/{self.repository}/contents/{PIN}?ref={commit}")
        content = member(document, "content")
        if member(document, "encoding") != "base64" or not isinstance(content, str):
            raise BumpError(f"GitHub returned {PIN} at {commit} without base64 content")
        try:
            data = base64.b64decode("".join(content.split()), validate=True)
        except (binascii.Error, ValueError) as error:
            raise BumpError(f"GitHub returned malformed base64 for {PIN} at {commit}") from error
        return parse_object(data, f"{PIN} at {commit}")


def parse_pull(document: object) -> Pull:
    number = member(document, "number")
    if type(number) is not int or number < 1:
        raise BumpError(f"pull request has an invalid number: {number!r}")
    if "auto_merge" not in document:
        raise BumpError(f"pull request #{number} does not report its auto-merge state")
    auto_merge = document["auto_merge"]
    return Pull(
        number=number,
        state=str(document.get("state")),
        merged=document.get("merged") is True,
        head_sha=expect_match(COMMIT_RE, member(document, "head", "sha"), f"#{number} head commit"),
        head_ref=str(member(document, "head", "ref")),
        base_ref=str(member(document, "base", "ref")),
        author_type=str(member(document, "user", "type") or ""),
        author_login=str(member(document, "user", "login") or ""),
        auto_merge=None
        if auto_merge is None
        else str(member(auto_merge, "merge_method") or "unknown").lower(),
    )


def release_age(document: dict[str, Any]) -> float | None:
    stamp = document.get("published_at") or document.get("created_at")
    try:
        moment = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    age = time.time() - moment.replace(tzinfo=datetime.timezone.utc).timestamp()
    return age if age >= -CLOCK_SKEW_SECONDS else None


def read_release(document: dict[str, Any], tag: str) -> tuple[Release, list[str]]:
    """Return the release with the required assets that are not uploaded yet."""
    listed = document.get("assets")
    if not isinstance(listed, list):
        raise BumpError(f"release {tag} has no assets list")
    ready: dict[str, Asset] = {}
    pending = []
    for system in PLATFORMS:
        name = asset_name(version_of(tag), system)
        found = [item for item in listed if member(item, "name") == name]
        if len(found) > 1:
            raise BumpError(f"release {tag} lists {name} more than once")
        if not found or member(found[0], "state") != "uploaded":
            pending.append(name)
            continue
        url = member(found[0], "browser_download_url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise BumpError(f"release asset {name} has a non-HTTPS download URL: {url!r}")
        digest = member(found[0], "digest")
        ready[system] = Asset(url=url, digest=digest if isinstance(digest, str) else "")
    published = document.get("published_at")
    return Release(tag, published if isinstance(published, str) else "", ready), pending


def parse_semver(tag: object) -> tuple[tuple[int, int, int], tuple[str, ...] | None] | None:
    if not isinstance(tag, str):
        return None
    match = SEMVER_RE.fullmatch(tag)
    if match is None:
        return None
    core = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    prerelease = tuple(match.group(4).split(".")) if match.group(4) is not None else None
    return core, prerelease


def is_older_semver(candidate: object, current: object) -> bool:
    left = parse_semver(candidate)
    right = parse_semver(current)
    if left is None or right is None:
        return False
    if left[0] != right[0]:
        return left[0] < right[0]
    left_pre, right_pre = left[1], right[1]
    if left_pre is None or right_pre is None:
        return left_pre is not None and right_pre is None
    for a, b in zip(left_pre, right_pre):
        if a == b:
            continue
        if a.isdigit() and b.isdigit():
            return int(a) < int(b)
        if a.isdigit() != b.isdigit():
            return a.isdigit()
        return a < b
    return len(left_pre) < len(right_pre)


def pin_matches(pin: dict[str, Any], release: Release) -> bool:
    if pin.get("tag") != release.tag or (pin.get("publishedAt") or "") != release.published:
        return False
    for system, asset in release.assets.items():
        entry = member(pin, "platforms", system)
        if member(entry, "url") != asset.url:
            return False
        if asset.digest and asset.digest != f"sha256:{member(entry, 'sha256')}":
            return False
    return True


def candidate_release(api: GitHub, upstream: str, args: argparse.Namespace) -> Release | None:
    """Fetch the wanted upstream release, or None while a new one still uploads."""
    base = f"/repos/{upstream}/releases"
    wanted = args.input_tag
    document = api.get(
        f"{base}/tags/{urllib.parse.quote(wanted, safe='')}" if wanted else f"{base}/latest"
    )
    tag = expect_match(TAG_RE, member(document, "tag_name"), "upstream release tag")
    if wanted and tag != wanted:
        raise BumpError(f"requested release {wanted} but GitHub returned {tag}")
    if document.get("draft") not in (None, False):
        raise BumpError(f"release {tag} is a draft")
    release, pending = read_release(document, tag)
    if not pending:
        return release
    missing = f"release {tag} has not uploaded {', '.join(pending)}"
    if args.event_name == "schedule":
        age = release_age(document)
        if age is not None and age < args.grace_seconds:
            say(f"{missing}; waiting for the next scheduled run")
            return None
    raise BumpError(missing)


def reconcile_outputs(main_sha: str, action: str, pull: Pull) -> dict[str, str]:
    return {
        "needs_bump": "false",
        "main_sha": main_sha,
        "reconcile_action": action,
        "reconcile_pr": str(pull.number),
        "reconcile_head_sha": pull.head_sha,
    }


def leave_untouched(scheduled: bool, message: str) -> dict[str, str]:
    if not scheduled:
        raise BumpError(message)
    say(message)
    return {"needs_bump": "false"}


def plan(api: GitHub, args: argparse.Namespace) -> dict[str, str]:
    scheduled = args.event_name == "schedule"
    local = parse_object(Path(args.upstream_json).read_bytes(), args.upstream_json)
    upstream = expect_match(REPOSITORY_RE, local.get("repo"), "upstream repository")

    held = api.open_pull(HELD_BRANCH)
    if held is not None and held.auto_merge is not None:
        say(f"held pull request #{held.number} has auto-merge enabled; disabling it")
        return reconcile_outputs(args.main_sha, "disable-auto", held)
    current = api.open_pull(BUMP_BRANCH)

    release = candidate_release(api, upstream, args)
    if release is None:
        return {"needs_bump": "false"}
    if pin_matches(local, release):
        say(f"{BASE} already pins {release.tag}")
        return {"needs_bump": "false"}
    if not args.input_tag and is_older_semver(release.tag, local.get("tag")):
        say(f"{BASE} pins newer release {local.get('tag')} than latest {release.tag}")
        return {"needs_bump": "false"}

    if held is not None:
        return leave_untouched(
            scheduled, f"held pull request #{held.number} must be reviewed and resolved first"
        )

    expected_head = ""
    if current is not None:
        problems = api.manual_changes(current)
        if problems:
            return leave_untouched(
                scheduled,
                f"refusing to overwrite modified pull request #{current.number}: "
                + "; ".join(problems),
            )
        if pin_matches(api.pin_at(current.head_sha), release):
            if current.auto_merge == "squash":
                say(f"pull request #{current.number} already bumps to {release.tag}")
                return {"needs_bump": "false"}
            say(f"pull request #{current.number} needs squash auto-merge")
            return reconcile_outputs(args.main_sha, "enable-squash", current)
        expected_head = current.head_sha

    say(f"{release.tag} needs a bump")
    return {
        "needs_bump": "true",
        "candidate_tag": release.tag,
        "main_sha": args.main_sha,
        "expected_bump_head_sha": expected_head,
        "reconcile_action": "",
    }


def probe(args: argparse.Namespace) -> None:
    if args.event_name not in ("schedule", "workflow_dispatch"):
        raise BumpError(f"unsupported event: {args.event_name!r}")
    if args.github_ref != f"refs/heads/{BASE}":
        raise BumpError(f"refusing to run from {args.github_ref!r}; run this workflow from {BASE}")
    expect_match(COMMIT_RE, args.main_sha, "main commit")
    if args.input_tag:
        expect_match(TAG_RE, args.input_tag, "tag input")
    api = GitHub(args.repository, os.environ.get(args.token_env, ""))
    emit(args.github_output, plan(api, args))


def read_regular(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise BumpError(f"not a regular file: {path}")
        return handle.read()


def raise_walk_error(error: OSError) -> None:
    raise error


def read_artifact(root: Path) -> dict[str, bytes]:
    if root.is_symlink() or not root.is_dir():
        raise BumpError(f"artifact {root} is not a real directory")
    found = set()
    for parent, directories, names in os.walk(root, onerror=raise_walk_error):
        for name in directories + names:
            path = Path(parent) / name
            relative = path.relative_to(root).as_posix()
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise BumpError(f"artifact contains a symlink: {relative!r}")
            if stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode):
                raise BumpError(f"artifact contains a non-regular file: {relative!r}")
            found.add(relative)
    if found != ALLOWLIST:
        raise BumpError(
            f"artifact files do not match the allowlist: unexpected={sorted(found - ALLOWLIST)} "
            f"missing={sorted(ALLOWLIST - found)}"
        )
    return {relative: read_regular(root / relative) for relative in sorted(ALLOWLIST)}


def check_pin(pin: dict[str, Any], tag: str, repo: str) -> None:
    if pin.get("tag") != tag:
        raise BumpError(f"{PIN} pins {pin.get('tag')!r}, not {tag}")
    version = version_of(tag)
    if pin.get("version") != version:
        raise BumpError(f"{PIN} version {pin.get('version')!r} does not match {tag}")
    if expect_match(REPOSITORY_RE, pin.get("repo"), f"{PIN} repo") != repo:
        raise BumpError(f"{PIN} pins repository {pin['repo']}, but {BASE} pins {repo}")
    platforms = pin.get("platforms")
    if not isinstance(platforms, dict) or set(platforms) != set(PLATFORMS):
        raise BumpError(f"{PIN} must pin exactly {', '.join(PLATFORMS)}")
    for system, entry in platforms.items():
        name = asset_name(version, system)
        if member(entry, "asset") != name:
            raise BumpError(f"{PIN} {system} asset is not {name}")
        url = member(entry, "url")
        expected = f"https://github.com/{repo}/releases/download/{tag}/{name}"
        if not isinstance(url, str) or urllib.parse.unquote(url) != expected:
            raise BumpError(f"{PIN} {system} url is not the {tag} release asset: {url!r}")
        digest = expect_match(SHA256_RE, member(entry, "sha256"), f"{PIN} {system} sha256")
        encoded = base64.b64encode(bytes.fromhex(digest)).decode("ascii")
        if member(entry, "hash") != f"sha256-{encoded}":
            raise BumpError(f"{PIN} {system} hash does not encode its sha256")


def marker_names(facts: dict[str, Any], label: str) -> list[str]:
    markers = member(facts, "capabilities", "pr58867Markers")
    if not isinstance(markers, list) or not markers or not all(isinstance(m, str) and m for m in markers):
        raise BumpError(f"{label} does not list capabilities.pr58867Markers")
    return sorted(markers)


def size_of(value: object) -> int:
    return len(value) if isinstance(value, (dict, list)) else 0


def degraded(before: object, after: object) -> bool:
    return size_of(before) > 0 and size_of(after) * 2 < size_of(before)


def required_hold_reasons(trusted: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    reasons = []
    before_sync = member(trusted, "capabilities", "serverClientSettingsSync")
    if type(before_sync) is not bool:
        raise BumpError(f"{BASE} {FACTS} does not state capabilities.serverClientSettingsSync")
    after_sync = member(candidate, "capabilities", "serverClientSettingsSync")
    if before_sync != after_sync:
        reasons.append(f"serverClientSettingsSync changed from {before_sync} to {after_sync}")
    if marker_names(trusted, f"{BASE} {FACTS}") != marker_names(candidate, FACTS):
        reasons.append("pr58867Markers changed")
    for section, before in trusted.items():
        if not isinstance(before, dict) or section == "capabilities":
            continue
        after = candidate.get(section)
        if degraded(before, after):
            reasons.append(f"{section} shrank from {size_of(before)} to {size_of(after)}")
        if section in ("clientSettings", "desktopSettings"):
            for key, spec_before in before.items():
                if not isinstance(after, dict) or key not in after:
                    continue
                had_default = isinstance(spec_before, dict) and "default" in spec_before
                has_default = isinstance(after[key], dict) and "default" in after[key]
                if had_default and not has_default:
                    reasons.append(f"{section}.{key} lost its default")
            continue
        for key, sub_before in before.items():
            sub_after = after.get(key) if isinstance(after, dict) else None
            if degraded(sub_before, sub_after):
                reasons.append(
                    f"{section}.{key} shrank from {size_of(sub_before)} to {size_of(sub_after)}"
                )
    return reasons


def check_facts(facts: dict[str, Any], pin: dict[str, Any], trusted: dict[str, Any], hold: str) -> None:
    for key, expected in (
        ("sourceRepo", pin["repo"]),
        ("sourceTag", pin["tag"]),
        ("runtimeVersion", pin["version"]),
    ):
        if facts.get(key) != expected:
            raise BumpError(f"{FACTS} {key} is {facts.get(key)!r}, not {expected}")
    expect_match(COMMIT_RE, facts.get("sourceCommit"), f"{FACTS} sourceCommit")
    if type(member(facts, "capabilities", "serverClientSettingsSync")) is not bool:
        raise BumpError(f"{FACTS} does not state capabilities.serverClientSettingsSync")
    if hold == "false":
        reasons = required_hold_reasons(trusted, facts)
        if reasons:
            raise BumpError(f"refusing hold=false on held transition: {'; '.join(reasons)}")


def check_destination(root: Path, relative: str) -> None:
    current = root
    for part in Path(relative).parts[:-1]:
        current = current / part
        if current.is_symlink() or not current.is_dir():
            raise BumpError(f"refusing to write through a symlink or non-directory: {current}")
    target = root / relative
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise BumpError(f"refusing to overwrite a symlink or non-regular file: {target}")


def checked_out_commit(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise BumpError(f"cannot read the checked out commit: {error}") from error
    return result.stdout.strip()


def validate_artifact(args: argparse.Namespace) -> None:
    tag = expect_match(TAG_RE, args.tag, "release tag")
    branch = {"true": HELD_BRANCH, "false": BUMP_BRANCH}.get(args.hold)
    if branch is None:
        raise BumpError(f"hold must be true or false, not {args.hold!r}")
    main_sha = expect_match(COMMIT_RE, args.expected_main_sha, "main commit")
    destination = Path(args.dest_dir)
    commit = checked_out_commit(destination)
    if commit != main_sha:
        raise BumpError(f"checked out {commit}, but the bump was built on {BASE} at {main_sha}")

    artifact = Path(args.artifact_dir)
    payloads = read_artifact(artifact)
    documents = {name: parse_object(payloads[name], name) for name in (PIN, FACTS, *EXAMPLES)}
    trusted = parse_object(read_regular(destination / PIN), f"{BASE} {PIN}")
    trusted_facts = parse_object(read_regular(destination / FACTS), f"{BASE} {FACTS}")
    repo = expect_match(REPOSITORY_RE, trusted.get("repo"), f"{BASE} {PIN} repo")
    check_pin(documents[PIN], tag, repo)
    check_facts(documents[FACTS], documents[PIN], trusted_facts, args.hold)
    try:
        codec = payloads[CODEC].decode("utf-8")
    except UnicodeDecodeError as error:
        raise BumpError(f"{CODEC} is not valid UTF-8") from error
    if not codec.strip():
        raise BumpError(f"{CODEC} is empty")

    for relative in payloads:
        check_destination(destination, relative)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    for relative, data in payloads.items():
        with os.fdopen(os.open(destination / relative, flags, 0o644), "wb") as handle:
            handle.write(data)
    shutil.rmtree(artifact)
    emit(args.github_output, {"branch": branch})


def required_token(name: str) -> str:
    token = os.environ.get(name, "")
    if not token:
        raise BumpError(f"{name} is not set")
    return token


def pre_publish(args: argparse.Namespace) -> None:
    main_sha = expect_match(COMMIT_RE, args.expected_main_sha, "main commit")
    expected_head = args.expected_bump_head_sha
    if expected_head:
        expect_match(COMMIT_RE, expected_head, "expected bump head commit")
    api = GitHub(args.repository, required_token(args.token_env))

    actual_main = api.branch_sha(BASE)
    if actual_main != main_sha:
        raise BumpError(f"{BASE} moved from {main_sha} to {actual_main} during the bump")
    held = api.open_pull(HELD_BRANCH)
    if held is not None:
        raise BumpError(f"held pull request #{held.number} must be resolved first")
    current = api.open_pull(BUMP_BRANCH)
    if current is not None:
        problems = api.manual_changes(current)
        if problems:
            raise BumpError(f"pull request #{current.number} was modified: {'; '.join(problems)}")
    if args.target_branch == BUMP_BRANCH:
        actual_head = current.head_sha if current is not None else ""
        if actual_head != expected_head:
            raise BumpError(
                f"{BUMP_BRANCH} changed during the bump: expected {expected_head or 'no branch'}, "
                f"found {actual_head or 'no branch'}"
            )
    say(f"{args.target_branch} is safe to publish on {BASE} at {main_sha}")


def run_gh(api: GitHub, arguments: list[str]) -> None:
    environment = {
        **os.environ,
        "GH_TOKEN": api.token,
        "GH_REPO": api.repository,
        "GH_PROMPT_DISABLED": "1",
    }
    try:
        subprocess.run(
            ["gh", *arguments], check=True, env=environment, timeout=COMMAND_TIMEOUT_SECONDS
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise BumpError(f"gh failed: {error}") from error


def reconcile_auto_merge(args: argparse.Namespace) -> None:
    expected_head = expect_match(COMMIT_RE, args.expected_head_sha, "expected head commit")
    expect_match(re.compile(r"[1-9][0-9]*"), args.pr_number, "pull request number")
    number = int(args.pr_number)
    branch = MODE_BRANCHES[args.mode]
    api = GitHub(args.repository, required_token(args.token_env))

    def settled(pull: Pull) -> bool:
        if args.mode == "enable-squash":
            return pull.merged or (pull.state == "open" and pull.auto_merge == "squash")
        return pull.state == "open" and pull.auto_merge is None

    def poll(goal: str, reached: Callable[[Pull], bool]) -> Pull:
        """Read until GitHub reports the goal, which can lag behind a push or merge call."""
        for attempt in range(POLL_ATTEMPTS):
            if attempt:
                time.sleep(POLL_DELAY_SECONDS)
            pull = api.read_pull(number)
            if pull.base_ref != BASE or pull.head_ref != branch:
                raise BumpError(
                    f"pull request #{number} merges {pull.head_ref!r} into {pull.base_ref!r}, "
                    f"not {branch} into {BASE}"
                )
            if pull.head_sha == expected_head and reached(pull):
                return pull
        raise BumpError(
            f"pull request #{number} did not reach {goal} at {expected_head}: "
            f"head={pull.head_sha} state={pull.state} auto-merge={pull.auto_merge}"
        )

    pull = poll("the expected head commit", lambda _: True)
    if args.require_pure_bot:
        problems = api.manual_changes(pull)
        if problems:
            raise BumpError(f"pull request #{number} was modified: {'; '.join(problems)}")
    if not settled(pull):
        if pull.state != "open":
            raise BumpError(f"pull request #{number} is {pull.state}, not open")
        if pull.auto_merge is not None:
            run_gh(api, ["pr", "merge", "--disable-auto", str(number)])
        if args.mode == "enable-squash":
            merge = ["pr", "merge", "--auto", "--squash", "--match-head-commit", expected_head]
            run_gh(api, [*merge, str(number)])
        poll(args.mode, settled)
    say(f"pull request #{number} satisfies {args.mode}")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="bump_workflow.py", allow_abbrev=False)
    commands = root.add_subparsers(dest="command", required=True)

    command = commands.add_parser("probe", allow_abbrev=False)
    command.add_argument("--repository", required=True)
    command.add_argument("--event-name", required=True)
    command.add_argument("--github-ref", required=True)
    command.add_argument("--main-sha", required=True)
    command.add_argument("--upstream-json", default=PIN)
    command.add_argument("--input-tag", default="")
    command.add_argument("--github-output", required=True)
    command.add_argument("--grace-seconds", type=int, default=1800)
    command.add_argument("--token-env", default="GITHUB_TOKEN")
    command.set_defaults(run=probe)

    command = commands.add_parser("validate-artifact", allow_abbrev=False)
    command.add_argument("--artifact-dir", default=".bump-artifact")
    command.add_argument("--dest-dir", default=".")
    command.add_argument("--tag", required=True)
    command.add_argument("--hold", required=True)
    command.add_argument("--expected-main-sha", required=True)
    command.add_argument("--github-output", required=True)
    command.set_defaults(run=validate_artifact)

    command = commands.add_parser("pre-publish", allow_abbrev=False)
    command.add_argument("--repository", required=True)
    command.add_argument("--target-branch", required=True, choices=(BUMP_BRANCH, HELD_BRANCH))
    command.add_argument("--expected-main-sha", required=True)
    command.add_argument("--expected-bump-head-sha", default="")
    command.add_argument("--token-env", default="GH_TOKEN")
    command.set_defaults(run=pre_publish)

    command = commands.add_parser("reconcile-auto-merge", allow_abbrev=False)
    command.add_argument("--repository", required=True)
    command.add_argument("--pr-number", required=True)
    command.add_argument("--mode", required=True, choices=tuple(MODE_BRANCHES))
    command.add_argument("--expected-head-sha", required=True)
    command.add_argument("--require-pure-bot", action="store_true")
    command.add_argument("--token-env", default="GH_TOKEN")
    command.set_defaults(run=reconcile_auto_merge)
    return root


def main(arguments: list[str] | None = None) -> int:
    args = parser().parse_args(arguments)
    try:
        args.run(args)
    except (BumpError, OSError) as error:
        say(f"{args.command}: error: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
