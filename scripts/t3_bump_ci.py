#!/usr/bin/env python3
"""CI helpers for the bump-t3 workflow.

Run with `python3 -I scripts/t3_bump_ci.py <command>`. The module uses only the
standard library so isolated mode can run it from a bare checkout.

Commands:
  dedupe          Print `duplicate` when an open chore/bump-t3 pull request on
                  main with squash auto-merge already pins the candidate on top
                  of the current main commit, and `proceed` otherwise. API and
                  input failures are logged to stderr and fail open to
                  `proceed`, because the check only avoids redundant work.
  write-output    Validate the pinned release tag and append `changed=true` and
                  `new_tag=<tag>` to the GitHub Actions output file.
  apply-artifact  Validate the downloaded bump artifact against an exact file
                  allowlist and the expected tag, copy it over the checkout
                  without following symlinks, and remove the artifact.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
BRANCH = "chore/bump-t3"
BASE = "main"
PIN_PATH = "releases/upstream.json"
SHA_RE = re.compile(r"[0-9a-f]{40}")
TAG_RE = re.compile(r"[vV]?[0-9A-Za-z][0-9A-Za-z.+_-]*")
ARTIFACT_FILES = frozenset(
    {
        PIN_PATH,
        "manifest/examples/minimal-compiled.json",
        "manifest/examples/full-compiled.json",
    }
)

Fetch = Callable[[str, "dict[str, str] | None"], Any]


class BumpError(Exception):
    """Raised when bump inputs fail validation."""


def log(message: str) -> None:
    print(f"bump-t3 dedupe: {message}", file=sys.stderr)


def validate_tag(tag: object) -> str:
    if not isinstance(tag, str) or TAG_RE.fullmatch(tag) is None:
        raise BumpError(f"refusing unsafe release tag: {tag!r}")
    return tag


class RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Fail on every redirect so the bearer token never follows one."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, f"refusing redirect to {newurl}", headers, fp
        )


def get_json(
    path: str, query: dict[str, str] | None, *, token: str, api: str = API
) -> Any:
    url = api + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "iced-t3-bump",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(RefuseRedirect)
    with opener.open(request, timeout=30) as response:
        return json.load(response)


def pull_matches(
    fetch: Fetch, base: str, pull: dict[str, Any], main_sha: str, candidate: dict[str, Any]
) -> bool:
    number = pull.get("number")
    head = pull.get("head") or {}
    head_sha = head.get("sha")
    if head.get("ref") != BRANCH or (pull.get("base") or {}).get("ref") != BASE:
        log(f"pull request #{number} does not merge {BRANCH} into {BASE}")
        return False
    auto_merge = pull.get("auto_merge")
    merge_method = auto_merge.get("merge_method") if isinstance(auto_merge, dict) else None
    if not isinstance(merge_method, str) or merge_method.lower() != "squash":
        log(f"pull request #{number} does not have squash auto-merge enabled")
        return False
    if not isinstance(head_sha, str) or SHA_RE.fullmatch(head_sha) is None:
        log(f"pull request #{number} has an invalid head SHA")
        return False
    commit = fetch(f"{base}/commits/{head_sha}", None)
    parents = [parent.get("sha") for parent in commit.get("parents") or []]
    if parents != [main_sha]:
        log(
            f"pull request #{number} head {head_sha} has parents {parents}, "
            f"not current {BASE} {main_sha}"
        )
        return False
    contents = fetch(f"{base}/contents/{PIN_PATH}", {"ref": head_sha})
    if contents.get("encoding") != "base64" or not isinstance(contents.get("content"), str):
        log(f"pull request #{number} returned {PIN_PATH} without base64 content")
        return False
    pinned = json.loads(base64.b64decode(contents["content"]).decode("utf-8"))
    if pinned != candidate:
        pinned_tag = pinned.get("tag") if isinstance(pinned, dict) else None
        log(
            f"pull request #{number} pins {pinned_tag!r}, "
            f"candidate pins {candidate.get('tag')!r}"
        )
        return False
    log(f"pull request #{number} already pins {candidate.get('tag')!r} on top of {BASE} {main_sha}")
    return True


def is_duplicate(fetch: Fetch, repository: str, main_sha: str, candidate_path: Path) -> bool:
    owner, _, name = repository.partition("/")
    if not owner or not name or "/" in name:
        raise BumpError("repository is not OWNER/NAME")
    if SHA_RE.fullmatch(main_sha) is None:
        raise BumpError("main SHA is not a full commit SHA")
    with candidate_path.open(encoding="utf-8") as handle:
        candidate = json.load(handle)
    if not isinstance(candidate, dict):
        raise BumpError("candidate pin is not a JSON object")
    base = f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}"
    pulls = fetch(f"{base}/pulls", {"state": "open", "head": f"{owner}:{BRANCH}", "base": BASE})
    if not isinstance(pulls, list) or not pulls:
        log("no open bump pull request")
        return False
    return any(
        pull_matches(fetch, base, pull, main_sha, candidate)
        for pull in pulls
        if isinstance(pull, dict)
    )


def dedupe_verdict(repository: str, main_sha: str, candidate_path: Path, api: str = API) -> str:
    try:
        token = os.environ["GITHUB_TOKEN"]

        def fetch(path: str, query: dict[str, str] | None) -> Any:
            return get_json(path, query, token=token, api=api)

        duplicate = is_duplicate(fetch, repository, main_sha, candidate_path)
    except Exception as exc:
        log(f"check failed, continuing with the bump: {type(exc).__name__}: {exc}")
        duplicate = False
    return "duplicate" if duplicate else "proceed"


def read_json_object(path: Path, label: str) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        document = json.load(handle)
    if not isinstance(document, dict):
        raise BumpError(f"{label} is not a JSON object")
    return document


def write_output(pin_path: Path, output_path: Path) -> str:
    tag = validate_tag(read_json_object(pin_path, PIN_PATH).get("tag"))
    with output_path.open("a", encoding="utf-8") as output:
        output.write("changed=true\n")
        output.write(f"new_tag={tag}\n")
    return tag


def collect_artifact(root: Path) -> set[str]:
    if root.is_symlink() or not root.is_dir():
        raise BumpError(f"{root} is not a real directory")
    found: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            full = Path(dirpath) / name
            mode = os.lstat(full).st_mode
            rel = full.relative_to(root).as_posix()
            if stat.S_ISLNK(mode):
                raise BumpError(f"artifact contains a symlink: {rel}")
            if name in dirnames:
                if not stat.S_ISDIR(mode):
                    raise BumpError(f"artifact contains a non-directory entry: {rel}")
                continue
            if not stat.S_ISREG(mode):
                raise BumpError(f"artifact contains a non-regular file: {rel}")
            found.add(rel)
    return found


def read_regular_nofollow(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise BumpError(f"{path} is not a regular file")
        return handle.read()


def write_regular_nofollow(dest_root: Path, rel: str, data: bytes) -> None:
    current = dest_root
    for part in Path(rel).parts[:-1]:
        current = current / part
        if current.is_symlink() or not current.is_dir():
            raise BumpError(f"refusing to write through non-directory or symlink: {current}")
    target = dest_root / rel
    if target.is_symlink():
        raise BumpError(f"refusing to overwrite symlink: {rel}")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise BumpError(f"refusing to overwrite non-regular file: {rel}")
        handle.write(data)


def apply_artifact(artifact: Path, dest_root: Path, tag: str) -> None:
    validate_tag(tag)
    found = collect_artifact(artifact)
    if found != ARTIFACT_FILES:
        raise BumpError(
            "artifact files do not match the allowlist: "
            f"unexpected={sorted(found - ARTIFACT_FILES)} "
            f"missing={sorted(ARTIFACT_FILES - found)}"
        )
    payloads: dict[str, bytes] = {}
    for rel in sorted(ARTIFACT_FILES):
        data = read_regular_nofollow(artifact / rel)
        try:
            document = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BumpError(f"{rel} is not valid JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise BumpError(f"{rel} is not a JSON object")
        if rel == PIN_PATH and document.get("tag") != tag:
            raise BumpError(f"{PIN_PATH} tag does not match the bump job output")
        payloads[rel] = data
    for rel in sorted(ARTIFACT_FILES):
        write_regular_nofollow(dest_root, rel, payloads[rel])
    shutil.rmtree(artifact)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CI helpers for the bump-t3 workflow.")
    sub = parser.add_subparsers(dest="command", required=True)

    dedupe = sub.add_parser(
        "dedupe",
        help="Print duplicate or proceed for the candidate pin. Reads GITHUB_TOKEN.",
    )
    dedupe.add_argument("--repository", required=True, help="OWNER/NAME of the repository.")
    dedupe.add_argument("--main-sha", required=True, help="Full SHA of the current main commit.")
    dedupe.add_argument("--candidate", required=True, type=Path, help="Candidate pin JSON file.")

    write = sub.add_parser("write-output", help="Validate the pin tag and write step outputs.")
    write.add_argument("--pin", type=Path, default=Path(PIN_PATH), help="Pinned release JSON file.")
    write.add_argument("--github-output", required=True, type=Path, help="GITHUB_OUTPUT file.")

    apply = sub.add_parser("apply-artifact", help="Validate and apply the bump artifact.")
    apply.add_argument("--artifact", type=Path, default=Path(".bump-artifact"))
    apply.add_argument("--dest", type=Path, default=Path("."), help="Checkout root to update.")
    apply.add_argument("--tag", required=True, help="Release tag from the bump job output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "dedupe":
        print(dedupe_verdict(args.repository, args.main_sha, args.candidate))
        return 0
    try:
        if args.command == "write-output":
            write_output(args.pin, args.github_output)
        else:
            apply_artifact(args.artifact, args.dest, args.tag)
    except (BumpError, OSError, ValueError) as exc:
        print(f"bump-t3 {args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
