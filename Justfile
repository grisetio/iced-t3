set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

self := quote(just_executable()) + " --justfile " + quote(justfile())

[doc("Format all Nix files in the repository")]
fmt:
    nix fmt

[doc("Check the formatting of all Nix files (use --verbose to list checked files)")]
fmt-check *args:
    #!/usr/bin/env bash
    set -euo pipefail
    verbose=0
    for arg in "$@"; do
        case "$arg" in
            -v|--verbose) verbose=1 ;;
            *) echo "usage: just fmt-check [-v | --verbose]" >&2; exit 2 ;;
        esac
    done
    if [ "$verbose" = 1 ]; then
        find . \( -name .git -o -name .work -o -name .direnv \) -prune -o -type f -name '*.nix' -print -exec nixfmt --check {} +
        echo "fmt-check: all Nix files are formatted"
    else
        find . \( -name .git -o -name .work -o -name .direnv \) -prune -o -type f -name '*.nix' -exec nixfmt --check {} +
    fi

[doc("Check source files for comments (use --verbose to list checked files)")]
no-comments *args:
    #!/usr/bin/env bash
    set -euo pipefail
    for arg in "$@"; do
        shift
        case "$arg" in
            -v) set -- "$@" --verbose ;;
            *) set -- "$@" "$arg" ;;
        esac
    done
    exec python3 checks/no-comments/check_no_comments.py --root . "$@"

[doc("Lint GitHub Actions workflows (use --verbose for actionlint details)")]
workflow-lint *args:
    #!/usr/bin/env bash
    set -euo pipefail
    verbose=0
    for arg in "$@"; do
        case "$arg" in
            -v|--verbose) verbose=1 ;;
            *) echo "usage: just workflow-lint [-v | --verbose]" >&2; exit 2 ;;
        esac
    done
    if [ "$verbose" = 1 ]; then
        actionlint -verbose
    else
        actionlint
    fi
    zizmor --offline --no-progress .github/workflows

[doc("Check formatting, comments, Nix code, and workflows (use --verbose for details)")]
lint *args:
    #!/usr/bin/env bash
    set -euo pipefail
    verbose=0
    for arg in "$@"; do
        case "$arg" in
            -v|--verbose) verbose=1 ;;
            *) echo "usage: just lint [-v | --verbose]" >&2; exit 2 ;;
        esac
    done
    if [ "$verbose" = 1 ]; then
        {{ self }} fmt-check --verbose
        {{ self }} no-comments --verbose
        echo "lint: deadnix --fail ."
        deadnix --fail .
        echo "lint: statix check ."
        statix check .
        {{ self }} workflow-lint --verbose
    else
        {{ self }} fmt-check
        {{ self }} no-comments
        deadnix --fail .
        statix check .
        {{ self }} workflow-lint
    fi

[doc("Run Python tests in parallel (use --verbose for per-test output)")]
test *args:
    python3 tests/run.py "$@"

[doc("Run lint and Python tests (use --verbose for details)")]
fast *args:
    #!/usr/bin/env bash
    set -euo pipefail
    verbose=0
    for arg in "$@"; do
        case "$arg" in
            -v|--verbose) verbose=1 ;;
            *) echo "usage: just fast [-v | --verbose]" >&2; exit 2 ;;
        esac
    done
    if [ "$verbose" = 1 ]; then
        {{ self }} lint --verbose
        {{ self }} test --verbose
    else
        {{ self }} lint
        {{ self }} test
    fi

[doc("Run all flake checks (use --verbose for build logs; other arguments go to nix flake check)")]
check *args:
    #!/usr/bin/env bash
    set -euo pipefail
    for arg in "$@"; do
        shift
        case "$arg" in
            -v|--verbose) set -- "$@" -L ;;
            *) set -- "$@" "$arg" ;;
        esac
    done
    exec nix flake check "$@"

[doc("Update pinned T3 Code release metadata from GitHub Releases")]
t3-bump *args:
    python3 scripts/t3_bump.py "$@"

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
