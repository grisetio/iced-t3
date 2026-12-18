# Security Policy

## Reporting a Vulnerability

Report security issues privately through [GitHub Security Advisories](https://github.com/grisetio/iced-t3/security/advisories/new). Do not open public issues for undisclosed vulnerabilities.

## Scope

`iced-t3` rejects plaintext credentials, auth headers, and `user:password@` URLs during Nix evaluation so secrets never enter `/nix/store`.
The reconciler (`t3-reconcile`) enforces `O_NOFOLLOW` and regular-file checks under the profile lock and writes profile files through atomic two-phase commits.
