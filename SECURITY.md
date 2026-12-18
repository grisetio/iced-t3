# Security Policy

## Reporting a Vulnerability

Report security issues privately through [GitHub Security Advisories](https://github.com/grisetio/iced-t3/security/advisories/new). Do not open public issues for undisclosed vulnerabilities.

## Scope

`iced-t3` rejects plaintext credentials, auth headers, and `user:password@` URLs during Nix evaluation so secrets never enter `/nix/store`.
Under the profile lock, `t3-reconcile` opens target files with `O_NOFOLLOW`, requires regular files, and commits updates in two phases.
