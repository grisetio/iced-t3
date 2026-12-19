# Contributing

## Checks Before Opening a PR

Run these checks locally before pushing:

```sh
just fmt
just no-comments
just test
nix flake check
```

## Code Rules

- Keep code files free of comments (`.nix`, `.py`, `.sh`, `.yml`, `.yaml`, `Justfile`). Line-1 `#!` shebangs and files under `fixtures/` are exempt.
- Keep default behavior strictly fork-independent. Gate fork-only options behind explicit opt-ins and checks for binary feature markers.
- Never symlink `/nix/store` paths over writable T3 files on disk (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`).
- Keep credentials, tokens, and auth headers out of Nix store outputs, manifests, ledgers, and logs.

## Automated T3 Code Bumps

`.github/workflows/bump-t3.yml` checks daily for a new upstream T3 Code release. A read-only job pins and verifies the release, regenerates the compiled example manifests, and runs `nix flake check`. A separate job opens the pull request with a GitHub App installation token. Configure the App with contents and pull request write access on this repository, then set:

- `BUMP_APP_CLIENT_ID` as a repository variable holding the App client ID.
- `BUMP_APP_PRIVATE_KEY` as a repository secret holding the App private key.

Pull requests opened by the App trigger the regular CI workflow automatically without manual workflow approval, unlike pull requests opened with `GITHUB_TOKEN`.
