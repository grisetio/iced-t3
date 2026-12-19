# iced-t3/AGENTS.md

## Architecture

`iced-t3` is a standalone Nix flake that provides a declarative adapter for T3 Code across Home Manager, NixOS, and nix-darwin without modifying T3 itself.

Repository layout:
1. `lib/`, `releases/`, `manifest/`, and `scripts/`: runtime pinning (`releases/upstream.json`, `lib/runtime.nix`, `scripts/t3_bump.py`), package builders (`lib/packages.nix`), the manifest contract (`manifest/schema.json`, `manifest/README.md`), and the build-time oracle (`lib/oracle.nix`, `scripts/t3_oracle.py`), which runs `t3 policy settings`, `t3 policy check`, and referential checks.
2. `reconciler/`: zero-dependency Python reconciler that applies the compiled manifest. It implements three-way reconciliation for sparse saves, atomic, leaf, record, and set strategies, safe retirement, `O_NOFOLLOW` and `S_ISREG` checks, profile locking, and crash-safe two-phase commits.
3. `modules/`: Home Manager (`homeManagerModules.default`), NixOS (`nixosModules.default`), and nix-darwin (`darwinModules.default`) modules exposing `programs.t3` and `services.t3`.
4. `cli/` and `skills/iced-t3/`: the `iced-t3` CLI (`settings`, `freeze`, `diff`, `adopt`) and the coding-agent skill (`SKILL.md`).
5. `tests/`, `checks/`, `templates/`, and `.github/`: unit and integration tests (`tests/`), the zero-comments check (`checks/no-comments/`), the starter flake template (`templates/default/`), and CI, release-bump, and Dependabot workflows (`.github/`).

## Rules

- Keep the adapter strictly fork-independent by default. Gate any fork-specific behavior behind explicit opt-in options backed by checks for feature markers in the binary.
- Never hardcode T3 setting names or schemas in the reconciler. Drive it from the compiled manifest (checks for reserved built-in theme IDs are part of the v1 manifest contract).
- Never symlink immutable store files over writable T3 files on disk (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`).
- Keep credentials and auth tokens out of outputs in `/nix/store`, manifests, ledgers, and logs.
- Keep code files free of comments (`.nix`, `.py`, `.sh`, `.bash`, `.zsh`, `.envrc`, `.yml`, `.yaml`, `Justfile`). Line-1 `#!` shebangs and test fixtures under `fixtures/` are exempt. Both `just no-comments` and `checks.<system>.no-comments` enforce this rule.
- Run `just fmt`, `just fast` (or `just lint` and `just test`), and `just check` (`nix flake check`) before committing, and make clean atomic commits.
- Keep task-scoped scratch files in `.work/<task>/` (gitignored).
