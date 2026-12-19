# Changelog

## Unreleased

- **Pinned runtime update**: Bumped the pinned T3 Code runtime from `v0.1.16` to `v0.1.17` and regenerated the compiled example manifests.
- **Automated updates**: Moved the bump workflow to a privilege-separated GitHub App that runs every 30 minutes, skips duplicate open pull requests, and enables squash auto-merge. Added weekly grouped Dependabot updates for pinned GitHub Actions.
- **CI streamlining**: Removed `magic-nix-cache-action` from CI, added formatting and Nix lint checks to the `Fast checks` job, removed duplicate runs of the Python and oracle tests across Nix checks, and added a `packages` flake check.
- **Local workflow and lint**: Added `fmt-check`, `lint`, `workflow-lint`, and `fast` recipes to `Justfile`, made `just test` concise by default (with `--verbose` for per-test output), added `shellcheck` to the dev shell, and extended the zero-comments checker to `.envrc`, `.bash`, and `.zsh`.
- **Documentation and branding**: Added theme-aware logo assets to `README.md` and audited facts and prose across the documentation and agent skill.

## v0.1.0 (2026-12-18)

Initial release.

- **Runtime pinning and updates**: Multi-platform `t3-runtime` derivation (`aarch64-darwin`, `x86_64-linux`, `aarch64-linux`), checks for feature markers in the binary, and `t3-bump` for pinning upstream or fork GitHub releases.
- **Build-time oracle**: `t3-oracle` validates manifests against the pinned `t3` binary (`t3 policy settings`, `t3 policy check`, and provider and role checks). Nix evaluation rejects plaintext secrets before any artifact enters `/nix/store`.
- **Crash-safe reconciler**: Zero-dependency `t3-reconcile` with three-way reconciliation for sparse saves, atomic, leaf, record, and set strategies, safe retirement, `O_NOFOLLOW` and regular-file checks, profile locking, and two-phase commits.
- **Declarative modules**: `homeManagerModules.default`, `nixosModules.default`, and `darwinModules.default` with `programs.t3`, `services.t3`, managed policies, shared `models` and `roles`, custom themes, and one-time migrations.
- **CLI and agent skill**: The `iced-t3` CLI (`settings`, `freeze`, `diff`, `adopt`) with secret scrubbing and Nix rendering, plus the `skills/iced-t3/SKILL.md` package.
- **Template and CI**: Starter flake template (`templates/default`), zero-comments check, and multi-platform GitHub Actions CI with automated `t3-bump` pull requests.
