# iced-t3 Catalog & Codec-Pack Extractor

Bump-time tool that reads `releases/upstream.json`, inspects the pinned `pingdotgg/t3code` TypeScript source, and generates two deterministic artifacts:

- `releases/upstream.facts.json`: structured catalog of T3 Code client settings, desktop settings, keybinding commands and grammar, theme constraints and CSS hooks, sidebar row layout constraints, provider driver defaults, and server-sync capability markers.
- `releases/upstream.codec.mjs`: self-contained, zero-dependency, minified, comment-free ESM validator bundle runnable directly with `node releases/upstream.codec.mjs`.

Each client setting in the facts file records its decoding default under `default`. An optional client setting without a decoding default omits `default` and sets `"hasDefault": false` instead. The extractor fails when a setting has no default and is not optional.

## Usage

Install the bump-time dependencies (`effect` and `esbuild`) into a temporary directory or `tools/catalog-extractor/node_modules`:

```bash
cd tools/catalog-extractor
npm install
node extract.mjs
```

For offline extraction from an existing `t3code` checkout (or with dependencies stored outside the repo):

```bash
node tools/catalog-extractor/extract.mjs \
  --source-dir /path/to/t3code \
  --deps-dir /path/to/deps
```

### CLI Options

- `--source-dir <dir>`: local checkout of `pingdotgg/t3code` at the target tag. When omitted, the extractor shallow-clones the repo and tag recorded in `releases/upstream.json` into a temporary directory.
- `--upstream-json <path>`: release metadata file (default: `releases/upstream.json`).
- `--facts-out <path>`: output path for the extracted facts JSON (default: `releases/upstream.facts.json`).
- `--codec-out <path>`: output path for the bundled codec CLI (default: `releases/upstream.codec.mjs`).
- `--deps-dir <dir>`: directory containing `node_modules` with `effect` and `esbuild`.

## Codec CLI Protocol

`releases/upstream.codec.mjs` runs under plain `node` with no `node_modules` directory:

- `node releases/upstream.codec.mjs version`: prints `{"runtimeVersion":"...","sourceCommit":"...","schemaVersion":1}`.
- `node releases/upstream.codec.mjs validate-client [--strict]`: validates a client settings JSON object from stdin using T3's `ClientSettingsSchema`.
- `node releases/upstream.codec.mjs validate-desktop [--strict]`: validates a desktop settings JSON object from stdin using T3's `DesktopSettings` constraints.
- `node releases/upstream.codec.mjs validate-theme-css`: validates `{"css":"..."}` from stdin using T3's `themeCssLoadsRemoteFiles` and maximum CSS length.
- `node releases/upstream.codec.mjs validate-sidebar-layout`: validates a sidebar row layout JSON object from stdin using T3's `sidebarRowLayoutProblem`.
- `node releases/upstream.codec.mjs validate-keybindings [--strict]`: validates a keybinding rules JSON array from stdin using T3's `KeybindingRule` schema and shortcut/when parser.
- `node releases/upstream.codec.mjs batch [--strict]`: validates a JSON array of `{"kind":"...","payload":...,"strict":false}` requests from stdin in one invocation.

All validation commands return `{"ok":true}` (exit `0`) or `{"ok":false,"errors":[...]}` (exit `1`), and never echo raw input values in error messages.
