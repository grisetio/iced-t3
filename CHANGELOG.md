# Changelog

## v0.1.0

Initial release.

- **Runtime pinning and updates**: Multi-platform `t3-runtime` derivation (`aarch64-darwin`, `x86_64-linux`, `aarch64-linux`), checks for binary feature markers, and `t3-bump` for pinning upstream or fork GitHub releases.
- **Build-time oracle**: `t3-oracle` validates manifests against the pinned `t3` binary (`t3 policy settings`, `t3 policy check`, and provider and role checks). Nix evaluation rejects plaintext secrets before any artifact enters `/nix/store`.
- **Crash-safe reconciler**: Zero-dependency `t3-reconcile` with three-way reconciliation for sparse saves, atomic/leaf/record/set strategies, safe retirement, `O_NOFOLLOW` and regular-file checks, profile locking, and two-phase commits.
- **Declarative modules**: `homeManagerModules.default`, `nixosModules.default`, and `darwinModules.default` with `programs.t3`, `services.t3`, managed policies, shared `models` and `roles`, custom themes, and one-time migrations.
- **CLI and agent skill**: Unified `iced-t3` CLI (`settings`, `freeze`, `diff`, `adopt`) with secret scrubbing and Nix rendering, plus the `skills/iced-t3/SKILL.md` package.
- **Template and CI**: Starter flake template (`templates/default`), zero-comments check, and multi-platform GitHub Actions CI with automated `t3-bump` PRs.
