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

[doc("Typecheck and verify ownership of the Blood codebase")]
blood-check *args:
    cd blood && blood check "$@"

[doc("Run Blood soundness, style, and dead-code lints")]
blood-lint *args:
    cd blood && blood lint --dead --entry iced_t3.main "$@"

[doc("Run native Blood unit tests")]
blood-test *args:
    #!/usr/bin/env bash
    set -euo pipefail
    extra=""
    for tok in ${NIX_LDFLAGS:-}; do
        case "$tok" in
            -L*) extra="$extra -rpath ${tok#-L}" ;;
        esac
    done
    if [ -n "$extra" ]; then
        export NIX_LDFLAGS="${NIX_LDFLAGS:-}$extra"
    fi
    cd blood && exec blood test "$@"

[doc("Extract upstream T3 catalog facts and codec pack from source")]
extract-catalog *args:
    node tools/catalog-extractor/extract.mjs "$@"

[doc("Check formatting, comments, Nix code, workflows, and Blood lints (use --verbose for details)")]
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
        echo "lint: blood check && blood lint"
        {{ self }} blood-check
        {{ self }} blood-lint
    else
        {{ self }} fmt-check
        {{ self }} no-comments
        deadnix --fail .
        statix check .
        {{ self }} workflow-lint
        {{ self }} blood-check
        {{ self }} blood-lint
    fi

[doc("Run Blood unit tests and schema checks (use --verbose for per-test output)")]
test *args:
    #!/usr/bin/env bash
    set -euo pipefail
    blood_args=()
    for arg in "$@"; do
        case "$arg" in
            -v|--verbose) ;;
            *) blood_args+=("$arg") ;;
        esac
    done
    {{ self }} blood-test "${blood_args[@]}"
    python3 -m unittest tests/test_manifest_schema.py
    python3 -m unittest tests/test_bump_workflow.py
    python3 checks/no-comments/test_no_comments.py

[doc("Run lint and tests, then check that the codec bundle reports its version (use --verbose for details)")]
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
    node releases/upstream.codec.mjs version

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

[doc("Update pinned T3 Code release metadata from GitHub Releases using native t3-bump")]
t3-bump *args:
    nix run .#t3-bump -- "$@"

[doc("Regenerate compiled example manifests from the pinned t3-runtime and upstream catalog")]
regenerate-examples:
    #!/usr/bin/env bash
    set -euo pipefail
    tmpdir="$(mktemp -d)"
    trap 'rm -rf "$tmpdir"' EXIT
    t3_bin="$(nix build --no-link --print-out-paths .#t3-runtime)/bin/t3"
    oracle="$(nix build --no-link --print-out-paths .#t3-oracle)/bin/t3-oracle"
    "$oracle" introspect \
        --t3-bin "$t3_bin" \
        --codec releases/upstream.codec.mjs \
        --facts releases/upstream.facts.json \
        --secret-rules data/secret-rules.json \
        --output "$tmpdir/introspection.json"
    for name in minimal full; do
        "$oracle" compile \
            --t3-bin "$t3_bin" \
            --schema manifest/schema.json \
            --introspection "$tmpdir/introspection.json" \
            --codec releases/upstream.codec.mjs \
            --facts releases/upstream.facts.json \
            --secret-rules data/secret-rules.json \
            --manifest "manifest/examples/${name}-raw.json" \
            --check-theme-files \
            --output "$tmpdir/${name}-compiled.json"
    done
    for name in minimal full; do
        mv "$tmpdir/${name}-compiled.json" "manifest/examples/${name}-compiled.json"
    done
