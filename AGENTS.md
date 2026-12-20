# iced-t3/AGENTS.md

## Rules

- Keep default behavior strictly fork-independent. Gate fork-only behavior behind explicit opt-ins backed by checks for feature markers in the binary.
- Never hardcode T3 setting names or schemas in `reconciler/`. Drive reconciliation from the compiled manifest (checks for reserved built-in theme IDs are part of the v1 manifest contract).
- Never symlink immutable `/nix/store` files over writable T3 profile files on disk (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`).
- Keep credentials and auth tokens out of `/nix/store` outputs, manifests, ledgers, and logs.
- Make clean atomic commits, and keep task-scoped scratch files in `.work/<task>/`.
