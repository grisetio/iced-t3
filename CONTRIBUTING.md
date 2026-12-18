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
