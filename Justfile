set shell := ["bash", "-euo", "pipefail", "-c"]

# Format all Nix files in the repository
fmt:
    nix fmt

# Run full flake checks (formatting, unit tests, live positive & negative oracle checks)
check:
    nix flake check

# Run hermetic Python unit test suite
test:
    python3 -m unittest discover -s tests -v

# Update pinned T3 Code release metadata via GitHub Releases API
t3-bump *args:
    python3 scripts/t3_bump.py {{args}}
