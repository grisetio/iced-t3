# iced-t3/AGENTS.md

## Architecture

`iced-t3` is a standalone Nix flake providing a declarative adapter for T3 Code across Home Manager, NixOS, and nix-darwin without modifying T3 itself.

Core layers:
1. `lib/` & `packages/`: runtime pinning (`release.json`, `t3-bump`), manifest schema contract (`manifest/schema.json`), and build-time validation oracle (`t3 policy settings` + `t3 policy check` + referential checks).
2. `reconciler/`: zero-dependency Python reconciler consuming the compiled Nix manifest, implementing sparse-save-safe three-way reconciliation, atomic/leaf/record/set strategies, safe retirement, `O_NOFOLLOW`/`S_ISREG` checks, profile locking, and crash-safe two-phase commits.
3. `modules/`: Home Manager (`homeManagerModules.default`), NixOS (`nixosModules.default`), and nix-darwin (`darwinModules.default`) modules exposing `programs.t3` / `services.t3`.

## Rules

- Keep the adapter strictly fork-independent by default. Any fork-specific behavior must live behind explicit opt-in options backed by binary feature-marker checks.
- Never hardcode T3 setting names or schemas in the reconciler; the reconciler must be driven purely by the versioned manifest compiled by Nix.
- Never symlink immutable Nix store files over writable T3 JSON files (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`).
- Keep credentials and auth tokens strictly out of Nix store outputs, manifests, ledgers, and logs.
- Write zero comments in code files (`.nix`, `.py`, `.sh`, `.yml`, `.yaml`, `Justfile`); line-1 `#!` shebangs and test fixtures under `fixtures/` are exempt. Enforced by `just no-comments` and `checks.<system>.no-comments`.
- Run `just fmt`, `just no-comments`, `just test`, and `nix flake check` before committing; make clean atomic commits.
- Keep task-scoped scratch files in `.work/<task>/` (gitignored).
