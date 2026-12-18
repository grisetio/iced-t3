set shell := ["bash", "-euo", "pipefail", "-c"]

[doc("Format all Nix files in the repository")]
fmt:
    nix fmt

[doc("Check source files for comments")]
no-comments *args:
    python3 checks/no-comments/check_no_comments.py --root . {{args}}

[doc("Run the Python unit tests and the comment checker tests")]
test:
    python3 -m unittest discover -s tests -v && python3 -m unittest discover -s checks/no-comments -v

[doc("Run all flake checks")]
check:
    nix flake check

[doc("Update pinned T3 Code release metadata from GitHub Releases")]
t3-bump *args:
    python3 scripts/t3_bump.py {{args}}
