# iced-t3/AGENTS.md

## Architecture

`iced-t3` is a standalone Nix flake that provides a declarative adapter for T3 Code across Home Manager, NixOS, and nix-darwin without modifying T3 itself.

Core layers:
1. `lib/`, `releases/`, and `scripts/`: runtime pinning (`releases/upstream.json`, `scripts/t3_bump.py`), package builders (`lib/packages.nix`), the manifest contract (`manifest/schema.json`), and the build-time oracle (`scripts/t3_oracle.py`, running `t3 policy settings`, `t3 policy check`, and referential checks).
2. `reconciler/`: zero-dependency Python reconciler that applies the compiled manifest. It implements three-way reconciliation for sparse saves, atomic/leaf/record/set strategies, safe retirement, `O_NOFOLLOW` and `S_ISREG` checks, profile locking, and crash-safe two-phase commits.
3. `modules/`: Home Manager (`homeManagerModules.default`), NixOS (`nixosModules.default`), and nix-darwin (`darwinModules.default`) modules exposing `programs.t3` and `services.t3`.
4. `cli/` and `skills/iced-t3/`: the `iced-t3` CLI (`settings`, `freeze`, `diff`, `adopt`) and the coding-agent skill (`SKILL.md`).

## Rules

- Keep the adapter strictly fork-independent by default. Gate any fork-specific behavior behind explicit opt-in options backed by checks for binary feature markers.
- Never hardcode T3 setting names or schemas in the reconciler. Drive the reconciler solely from the versioned manifest that Nix compiles.
- Never symlink immutable store files over writable T3 files on disk (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`).
- Keep credentials and auth tokens out of Nix store outputs, manifests, ledgers, and logs.
- Keep code files free of comments (`.nix`, `.py`, `.sh`, `.yml`, `.yaml`, `Justfile`). Line-1 `#!` shebangs and test fixtures under `fixtures/` are exempt. Enforced by `just no-comments` and `checks.<system>.no-comments`.
- Run `just fmt`, `just no-comments`, `just test`, and `nix flake check` before committing, and make clean atomic commits.
- Keep task-scoped scratch files in `.work/<task>/` (gitignored).
