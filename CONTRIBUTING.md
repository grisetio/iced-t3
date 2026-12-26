# Contributing

## Checks Before Opening a PR

Run these checks locally before pushing:

```sh
just fmt
just fast
just check
```

- `just fmt` formats all Nix files.
- `just fast` runs `just lint` (formatting check, zero-comments check, `deadnix`, `statix`, `actionlint` with `shellcheck`, `zizmor`, `blood check`, and `blood lint`), then a concise `just test`, then `node releases/upstream.codec.mjs version` to check that the codec bundle reports its version.
- `just check` runs `nix flake check`.
- Validation recipes (`fmt-check`, `no-comments`, `workflow-lint`, `lint`, `test`, `fast`, and `check`) accept `--verbose` (or `-v`) for detailed output.

## Code Rules

- Keep code files free of comments (`.blood`, `.nix`, `.mjs`, `.py`, `.sh`, `.bash`, `.zsh`, `.envrc`, `.yml`, `.yaml`, `Justfile`). Line-1 `#!` shebangs and test fixtures under `tests/**/fixtures/` are exempt.
- Keep default behavior strictly fork-independent. Gate fork-only options behind explicit opt-ins and checks for feature markers in the binary.
- Never symlink `/nix/store` paths over writable T3 files on disk (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`).
- Keep credentials, tokens, and auth headers out of outputs in `/nix/store`, manifests, ledgers, and logs.

## Automated Updates

### T3 Code Releases (`.github/workflows/bump-t3.yml`)

This workflow runs on a 6-hour safety-net schedule (GitHub may delay or skip scheduled runs) and supports `workflow_dispatch` to check for a new upstream T3 Code release. A read-only job pins and verifies the release, regenerates the compiled example manifests, and runs `nix flake check`. A separate job opens the pull request with a token from a GitHub App and enables squash auto-merge. The pull request merges once all four required checks on `main` pass.

Scheduled runs inspect open `chore/bump-t3` and `chore/bump-t3-held` pull requests before downloading tarballs or installing Nix. If a pure bot bump pull request already pins the same release, the workflow skips the build and only reconciles squash auto-merge if needed. If an open bump pull request has manual commits, extra files, or targets another base, or if a held pull request (`chore/bump-t3-held`) is open, scheduled runs leave it untouched (disabling auto-merge on a held pull request if it was turned on). API errors and orphaned `chore/bump-t3` or `chore/bump-t3-held` branches without an open pull request fail closed instead of overwriting branch state.

When a release changes a tracked capability (such as `serverClientSettingsSync`) or catalog extraction degrades, the workflow opens `chore/bump-t3-held` with auto-merge disabled, and `.github/workflows/bump-review.yml` reports a non-required `Bump hold review` failure to signal manual review.

To pin a specific release, trigger the workflow manually from `main` with the optional `tag` input (for example `v0.1.17`). Manual runs enforce the same ownership guards and fail rather than overwriting a modified or held pull request.

Grant the GitHub App write access to contents and pull requests on this repository, then configure:

- `BUMP_APP_CLIENT_ID`: repository variable for the App's client ID.
- `BUMP_APP_PRIVATE_KEY`: repository secret for the App's private key.

Pull requests opened by the App trigger CI automatically without manual approval, unlike pull requests opened with `GITHUB_TOKEN`.

### GitHub Actions (`.github/dependabot.yml`)

Dependabot opens one grouped pull request each week to update pinned GitHub Actions after a 7-day cooldown on new releases.
