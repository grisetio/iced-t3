# iced-t3

Put [T3 Code](https://t3.codes) on ice with Nix.

`iced-t3` is a declarative Nix adapter for T3 Code across Home Manager, NixOS, and nix-darwin. It requires zero changes to T3 Code itself, validates your declared settings against the pinned `t3` binary at build time, and reconciles writable T3 JSON files safely without corrupting cross-provider model selections or resurrecting UI-reset defaults.

## Design goals

- **Upstream-first, fork-compatible:** Works out of the box with stock `pingdotgg/t3code` releases (or `numtide/llm-agents.nix`), while allowing explicit opt-in to fork-only features verified against the pinned binary.
- **Trivial T3 upgrades:** Build-time introspection (`t3 policy settings` and `t3 policy check`) extracts built-in defaults and validates declared settings automatically. New T3 settings work with zero module edits; renamed or removed keys fail `nix flake check` with the exact offending option path.
- **Correct settings reconciliation:** Supports `enforce`, sparse-save-safe three-way `default`, and `seedOnce` ownership modes with atomic `ModelSelection` replacement, leaf-level provider ownership, safe MCP retirement, profile lock coordination, and crash-safe two-phase commits across `settings.json`, `desktop-settings.json`, `client-settings.json`, and `keybindings.json`.
- **Cross-platform:** Unified `systemd` (Linux) and `launchd` (macOS) server support, plus shared model and thinking registries across T3 and terminal harnesses.
