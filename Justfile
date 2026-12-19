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

[doc("Regenerate compiled example manifests from the pinned t3-runtime")]
regenerate-examples:
    #!/usr/bin/env bash
    set -euo pipefail
    tmpdir="$(mktemp -d)"
    trap 'rm -rf "$tmpdir"' EXIT
    t3_bin="$(nix build --no-link --print-out-paths .#t3-runtime)/bin/t3"
    oracle="$(nix build --no-link --print-out-paths .#t3-oracle)/bin/t3-oracle"
    "$oracle" introspect --t3-bin "$t3_bin" --output "$tmpdir/introspection.json"
    for name in minimal full; do
        "$oracle" compile \
            --t3-bin "$t3_bin" \
            --schema manifest/schema.json \
            --introspection "$tmpdir/introspection.json" \
            --manifest "manifest/examples/${name}-raw.json" \
            --check-theme-files \
            --output "$tmpdir/${name}-compiled.json"
    done
    for name in minimal full; do
        mv "$tmpdir/${name}-compiled.json" "manifest/examples/${name}-compiled.json"
    done
