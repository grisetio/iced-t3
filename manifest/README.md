# Reconciler Manifest Contract (v1)

This directory defines the versioned JSON contract (`schemaVersion: 1`) between three layers of `iced-t3`:

- **Nix module compiler (`modules/shared/compiler.nix`):** emits a **raw manifest** validated by `#/$defs/rawManifest` in `manifest/schema.json`.
- **Build-time oracle (`t3-oracle`):** validates the raw manifest against the pinned `t3` binary (`t3 policy settings` and `t3 policy check`), checks referential and structural rules, and compiles a **compiled manifest** validated by the top-level schema in `manifest/schema.json`.
- **Python reconciler (`reconciler/`):** consumes only the **compiled manifest** and updates profile files on disk.

## 1. Raw vs Compiled Manifests and Zero Hardcoded Settings

The reconciler never hardcodes T3 setting names, built-in defaults, or version-specific schemas. All setting metadata comes from the compiled manifest.

| Field | Raw manifest (`#/$defs/rawManifest`) | Compiled manifest (top-level schema) |
| --- | --- | --- |
| `schemaVersion` | Required (`1`) | Required (`1`) |
| `runtimeVersion` | Optional (verified if present) | Required (populated from `t3 --version`) |
| `targets` | Required (`minProperties: 1`) | Required (`minProperties: 1`) |
| `operations` | Required (may be `[]`) | Required (may be `[]`) |
| `operations[].expectedPersistedForms` | Optional (normally omitted) | Required (`minItems: 1`) |
| `operations[].leafUnits` | Optional on `leaves`, forbidden otherwise | Required on `leaves` (`minItems: 1`), forbidden otherwise |
| `themes` | Optional (defaults to `{}`) | Required |
| `migrations` | Optional (defaults to `[]`) | Required |
| `defaults` | Optional | Required (extracted from `t3 policy settings`) |

Schema URI: `https://iced-t3.griset.io/manifest/v1/schema.json` (JSON Schema Draft 2020-12).

## 2. Target Layout, Permissions, and Path Safety

All five standard targets live under one resolved profile root (`stateDir`, normally `<baseDir>/userdata`). Each target declares a `relativePath` under `stateDir`, a `format`, and octal permissions.

| Target ID | Default `relativePath` | `format` | `permissions` | `dirPermissions` | Notes |
| --- | --- | --- | --- | --- | --- |
| `serverSettings` | `settings.json` | `json-object` | `0600` | n/a | Validated against `t3 policy check` |
| `desktopSettings` | `desktop-settings.json` | `json-object` | `0600` | n/a | Desktop shell settings |
| `clientSettings` | `client-settings.json` | `json-object` | `0600` | n/a | UI and client preferences |
| `keybindings` | `keybindings.json` | `json-array` | `0644` | n/a | Array of keybinding rules (max 256) |
| `themes` | `themes` | `theme-files` | `0644` | `0755` | Directory of regular `<id>.json` files |

### Path safety and symlink rejection

- Target IDs must match `^[a-zA-Z][a-zA-Z0-9_-]{0,63}$`.
- `relativePath` (and `importLegacySeedLedger.params.legacyRelativePath`) must be a non-empty relative path. It cannot have a leading or trailing `/`, empty segments (`//`), backslashes (`\`), `.` or `..` segments, or ASCII control characters. Dotfiles such as `.nix-defaults-seeded.json` are valid.
- After normalization, no two targets may map to the same path or to an ancestor and descendant pair.
- Never symlink store files over writable T3 files on disk (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`) or over theme files under `themes/`.
- The reconciler opens existing target files, theme files, legacy ledgers, and its own ledger with `O_NOFOLLOW`. It verifies `S_ISREG(st_mode)` for files and `S_ISDIR` for directories, and rejects symlinks on parent path segments under `stateDir`. If it encounters a symlink where a regular file or managed directory is expected, it aborts cleanly with an error.

## 3. Modes, Strategies, and Retirement Compatibility

Each operation specifies an ownership `mode`, a merge `strategy`, a `path` as an array of segments, a canonical `value`, and a `retire` action for when the operation is later removed from the manifest. Because `path` is an array rather than a dotted string, keys such as `"github.com"` stay unambiguous.

### Modes

| Mode | Behavior while declared | Behavior when removed from manifest |
| --- | --- | --- |
| `enforce` | Always converges the live value on disk to `value`. | Applies `retire` unconditionally to previously owned keys, entries, or members. |
| `default` | Runs three-way reconciliation for sparse saves. Updates disk only while it matches the previous activation's `expectedPersistedForms`, or when uninitialized on first activation. Preserves user edits and UI resets. | Applies `retire` only if disk still matches the ledger's recorded `expectedPersistedForms`. Otherwise releases ownership and leaves the user's value untouched. |
| `seedOnce` | Writes `value` only if the unit has never been seeded in the ledger and is absent on disk. Never overwrites afterward. | Never retired. `retire` must be `"none"`. |

### Strategy, Target, Path, Value, and Retire Matrix

| Strategy | Allowed target `format` | `path` constraint | `value` constraint | Allowed `retire` values |
| --- | --- | --- | --- | --- |
| `atomic` | `json-object` (`path.length >= 1`) or `json-array` (`path == []`) | `>= 1` for object, `[]` for array | Any JSON value (no absent sentinel) | `none`, `removeKey` (`none` only on `json-array`) |
| `leaves` | `json-object` | `path.length >= 1` | Non-empty JSON object (`minProperties: 1`) | `none`, `removeKey` |
| `recordEntry` | `json-object` | `path.length >= 2` | JSON object | `none`, `removeEntryIfOwned`, `removeKey` |
| `setMembers` | `json-object` | `path.length >= 1` | JSON array of unique canonical members | `none`, `removeOwnedMembers`, `removeKey` |
| `keybindingRules` | `json-array` | `path == []` | JSON array (`<= 256`) of unique `{key, command, when?}` rules | `none`, `removeOwnedMembers` |

### Universal operation invariants

- Operations must never reference a `theme-files` target.
- Operation `id` values must be unique across the manifest.
- If `mode` is `"seedOnce"`, `retire` must be `"none"`.
- No two operations on the same target may share a path or have an ancestor and descendant path relationship. For `leaves` operations, this check includes every expanded path in `leafUnits`.
- The sentinel object `{"__iced_t3_absent__": true}` is reserved for `expectedPersistedForms`. Literal `{"__iced_t3_absent__": true}` is forbidden anywhere inside an operation's `value`, including nested objects and arrays.

## 4. Three-Way Reconciliation for Sparse Saves (`mode: "default"`)

T3 writes settings sparsely. When a setting equals its built-in default, T3 omits the key from disk. When a user resets a setting back to its built-in default in the UI, T3 also removes the key from disk. A naive two-way reconciler cannot tell "never configured" apart from "the user reset this setting back to default".

### `expectedPersistedForms` and the absent sentinel

For every operation (and every leaf inside `leafUnits`), `t3-oracle compile` computes `expectedPersistedForms`: the list of canonical JSON representations that T3 may leave on disk for the declared `value`.

- It always includes the canonical `value` itself.
- If `value` equals the runtime's built-in default from `defaults`, `t3-oracle compile` also appends `{"__iced_t3_absent__": true}`.
- When comparing live disk state to `expectedPersistedForms`, a missing key on disk is represented as `{"__iced_t3_absent__": true}`.

### Three-way state transition table (`mode: "default"`)

Let `L` be the previous ledger record for this unit (if any), `prevForms` be `L.expectedPersistedForms`, and `disk` be the current canonical value on disk (or `{"__iced_t3_absent__": true}` if absent). `newValue` and `newForms` come from the compiled manifest.

| Case | Ledger state `L` | Disk state `disk` | Interpretation | Reconciler action | Ledger update |
| --- | --- | --- | --- | --- | --- |
| 1. First activation, key absent | None | Absent | Uninitialized setting | Write `newValue` (or leave absent if `{"__iced_t3_absent__": true}` is in `newForms` and key is already absent) | Record `newForms`, `mode`, `strategy`, `retire` |
| 2. First activation, key already present | None | Matches `newForms` | Existing value already matches declaration | Leave disk untouched | Record `newForms`, `mode`, `strategy`, `retire` |
| 3. First activation, user value present | None | Does not match `newForms` | Value already customized by the user | Preserve `disk`; do not overwrite | Record `newForms` so future runs still see `disk != prevForms` |
| 4. Subsequent activation, unchanged | Exists | Matches `prevForms` | User has not edited or reset this setting | Converge disk to `newValue` (write if `newValue` changed) | Update `expectedPersistedForms` to `newForms` |
| 5. Subsequent activation, user edited | Exists | Present, does not match `prevForms` | User modified the setting in T3 | Preserve `disk`; do not overwrite | Keep `prevForms` (update only if `disk` later matches `newForms`) |
| 6. Subsequent activation, user reset to default | Exists, absent sentinel NOT in `prevForms` | Absent | Previously managed non-default value was reset to default by the user | Preserve absence; do **not** reapply `newValue` | Keep ledger ownership with `prevForms` so future runs respect the reset |
| 7. Subsequent activation, runtime upgrade | Exists, absent sentinel IN `prevForms` | Absent | Previously declared value matched the old runtime's default, so T3 omitted the key | Absent matches `prevForms`, so setting is unchanged; apply `newValue` | Update `expectedPersistedForms` to `newForms` |
| 8. Subsequent activation, user manually matched new value | Exists | Does not match `prevForms`, but matches `newForms` | User changed setting to the exact new declared value | Leave disk untouched | Update `expectedPersistedForms` to `newForms` |

**Why the ledger stores `prevForms` instead of only the previous `value`:**
Suppose in T3 `v0.1.16` the user declares `automaticGitFetchInterval: 60000`. That value is non-default, so `prevForms = [60000]`. Later, the user resets it to the default `30000` in T3, which deletes the key from `settings.json`. On the next activation, `disk` is absent (`{"__iced_t3_absent__": true}`). Because the sentinel is **not** in `prevForms`, Case 6 recognizes a deliberate reset and refuses to reapply `60000`. Conversely, if the user previously declared `automaticGitFetchInterval: 30000` (matching the default, so `prevForms = [30000, {"__iced_t3_absent__": true}]`), an absent key matches `prevForms` (Case 7). Changing the Nix declaration to `45000` or upgrading T3 then applies the new value cleanly.

### Per-leaf `leafUnits` for `strategy: "leaves"`

When an operation uses `strategy: "leaves"`, `t3-oracle compile` flattens the declared object into independent `leafUnits`, each with its own full `path`, leaf `value`, and leaf `expectedPersistedForms`.

For example, `storageCleanup` with `{ "logsAfterDays": 14, "worktreeOnMerge": false }` compiles to two independent leaf units:

- `["storageCleanup", "logsAfterDays"]`: `value: 14`, `expectedPersistedForms: [14]`
- `["storageCleanup", "worktreeOnMerge"]`: `value: false`, `expectedPersistedForms: [false, {"__iced_t3_absent__": true}]`

The reconciler handles, records, and retires each leaf unit independently:

- Editing `storageCleanup.logsAfterDays` in the T3 UI marks only that leaf diverged.
- Updating `storageCleanup.worktreeOnMerge` in Nix still applies cleanly without overwriting `storageCleanup.logsAfterDays`.
- Removing only `worktreeOnMerge` from the Nix object retires only that leaf.
- When all keys inside a parent created by `leaves` are retired and the parent becomes empty, the reconciler removes that parent only if no sibling user keys remain inside it.

### Retirement semantics

When an operation or leaf unit present in the previous ledger is no longer declared in the new manifest:

- **`mode: "default"`:** Check whether the current disk value matches the ledger's stored `expectedPersistedForms`. If it matches, run `retire`. If the user modified it, remove the entry from the ledger and leave the user's value on disk.
- **`mode: "enforce"`:** Run `retire` unconditionally on previously owned keys, entries, or members, then remove the entry from the ledger.
- **`mode: "seedOnce"`:** Never retired (`retire` is always `"none"`). Keep the seeded record so a re-added `seedOnce` operation does not overwrite user data.
- **`removeKey`:** Delete the key at `path` (or leaf `path`).
- **`removeEntryIfOwned` (`recordEntry`):** Delete the entire record entry at `path` (such as `mcpServers.github` or `providerInstances.codex`) if it is owned by the reconciler, and unchanged for `default`.
- **`removeOwnedMembers` (`setMembers` and `keybindingRules`):** Track the exact members that the reconciler added in `ownedMembers`. Never claim ownership of a member that already existed on disk before the reconciler managed that operation. On retirement, or when a member is removed from `value`, remove only members listed in `ownedMembers`.

## 5. Atomic `ModelSelection` Rule and Referential Integrity

Any setting whose last path segment ends with `ModelSelection` (such as `defaultModelSelection`, `fallbackModelSelection`, `textGenerationModelSelection`, `reviewGuideModelSelection`, `sourceControlWriterModelSelection`, or `speechPostProcessingModelSelection`) **must** use `strategy: "atomic"`, never `"leaves"`.

A `ModelSelection` object couples three fields: `{ "instanceId": "...", "model": "...", "options"?: [...] }`. Reconciling those fields as separate leaves can produce a broken mix across providers, such as keeping a user's `instanceId: "claudeAgent"` while updating `model` to `"gpt-6-luna"` or leaving incompatible `options`. Replacing the selection atomically prevents partial mixes.

Referential integrity rules enforced at compile time by `t3-oracle`:

- Every non-null `*ModelSelection` must match `{ "instanceId": non-empty string, "model": non-empty string, "options"?: [{ "id": non-empty string, "value": string | number | boolean }] }` with unique option IDs and no extra keys.
- Unless the operation sets `"allowExternalInstance": true`, `instanceId` must exist and be enabled in the manifest's declared `providerInstances` (or `textGenerators` for non-review-guide selections).
- Every declared `providerInstances.<id>` entry, including leaf-level declarations, must declare a non-empty `driver` so activation on a fresh profile writes a valid T3 entry. Drivers that default to disabled in T3 (`cursor`, `fx`, `kiro`, `muse`, `pi`, `opencode`, `antigravity`) must explicitly set `"enabled": true` before a `*ModelSelection` may reference them. Legacy `"grok"` instances are always disabled.
- Referencing an instance declared with `"enabled": false` always fails compilation, even when `allowExternalInstance` is `true`.

## 6. Nullable `providerModelPreferences` Rule

In `serverSettings` (`settings.json`), T3's built-in default for `providerModelPreferences` is `null`, **not** `{}`.

- `null` and `{}` are distinct values in `settings.json`.
- When a manifest declares `providerModelPreferences: null`, `expectedPersistedForms` contains `[null, {"__iced_t3_absent__": true}]`.
- When a manifest declares `providerModelPreferences: {}`, `expectedPersistedForms` contains `[{}]` only, without the absent sentinel.

An operation manages `providerModelPreferences` in one of two shapes:

- **Whole object:** `path: ["providerModelPreferences"]` with `strategy: "atomic"` (for `null`, `{}`, or a full object) or `strategy: "leaves"` (for a non-empty object `{ "<id>": { "hiddenModels": string[], "modelOrder": string[] } }`). With `"atomic"`, it replaces every instance's preferences, including ones T3 saved for instances Nix does not declare.
- **Per instance:** `path: ["providerModelPreferences", "<id>"]` with `strategy: "recordEntry"` and a value of `{ "hiddenModels": string[], "modelOrder": string[] }`. The Nix modules compile `programs.t3.providers.<id>.{hiddenModels,modelOrder}` this way so entries for other instances survive activation and retirement. `retire: "removeEntryIfOwned"` removes only the owned entry.

The two shapes overlap, so one manifest cannot use both. T3 rejects a policy that locks `providerModelPreferences.<id>` ("inside a setting that can be empty"), so `t3-oracle` combines every per-instance entry into one `providerModelPreferences` value for `t3 policy check`.

### Null ancestors

The reconciler treats a `null` ancestor of a managed path as an empty object only when the manifest's `defaults` give that ancestor (by its dotted name) `{"hasDefault": true, "value": null}`. Only the `serverSettings` target has runtime defaults. Reads, retirement, and `removeRecordEntry` migrations then see the entry as absent, and the first write below it replaces `null` with an object. Every other non-object ancestor, including `null` where the runtime default is not `null`, is a conflict.

By contrast, preference objects in `clientSettings` (`client-settings.json`) default to `{}` when unset. Do not conflate the two targets.

## 7. Keybindings Normalization and Conflict Semantics

The `keybindings` target (`keybindings.json`) has `format: "json-array"`, `permissions: "0644"`, and operations using `strategy: "keybindingRules"` with `path: []`.

- `value` is an array of at most **256** rule objects, each matching `{ "key": non-empty string, "command": non-empty string, "when"?: non-empty string }` with no extra keys.
- **Canonical identity:** two rules represent the same binding if they have the same normalized `key`, the same `command`, and the same normalized `when` clause:
  - Normalize `key` by trimming whitespace, lowercasing all tokens, and sorting modifier tokens in canonical order (`mod`, `ctrl`, `alt`, `shift`, `meta`) before the primary key token. Apply this to every chord segment in space-separated multi-chord shortcuts.
  - Normalize `when` by trimming leading and trailing whitespace and collapsing internal whitespace. Treat an absent `when` as distinct from a non-empty `when`.
- **Conflicts and startup backfill:** T3 loads `keybindings.json` at startup and backfills built-in default bindings that are not overridden. The reconciler must:
  - Preserve user-authored rules already present in `keybindings.json`.
  - Deduplicate by canonical identity so repeated runs never append duplicate rules.
  - Record only reconciler-added rules in `ownedMembers` so `retire: "removeOwnedMembers"` removes only rules owned by `iced-t3` and never deletes user bindings.
  - Enforce the 256-entry cap after merging user and managed rules, failing loudly before writing if the merged array exceeds 256 entries.

## 8. Themes Management

Custom themes live in the `themes` target (`<stateDir>/themes`, `format: "theme-files"`, file permissions `0644`, directory permissions `0755`).

- The reconciler copies each declared theme from `sourcePath` as a **regular file** at `<stateDir>/themes/<id>.json` after checking that the source bytes match `contentHash` (SHA-256). It never creates a symlink to the Nix store.
- Theme IDs must match `^[a-z0-9][a-z0-9-]{0,47}$` and must not collide with any of T3's **14 reserved built-in theme IDs**:
  `system`, `light`, `dark`, `t3-code`, `t3-chat`, `grove`, `ocean`, `ember`, `iris`, `t3-chat-dark`, `t3-grove`, `t3-ocean`, `t3-ember`, `t3-iris`.
- Hard limits: at most **32** custom themes and at most **2 MiB** (`2097152` bytes) total theme data across all declared themes.
- Default `mode` is `"enforce"`. Default `retire` is `"removeFile"` for `"enforce"` and `"default"`, and `"none"` for `"seedOnce"`. The schema rejects `mode: "seedOnce"` with `retire: "removeFile"`.
- For `mode: "default"`, the reconciler compares the SHA-256 hash of `<stateDir>/themes/<id>.json` against the ledger's recorded `contentHash` to detect user edits before updating or retiring.

Example `themes` entry (note that `manifest/examples/full-raw.json` keeps `"themes": {}` so CI can compile it without host-specific file paths):

```json
{
  "themes": {
    "nord-frost": {
      "sourcePath": "/nix/store/00000000000000000000000000000000-nord-frost.json",
      "contentHash": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "mode": "default",
      "retire": "removeFile"
    }
  }
}
```

## 9. Explicit Versioned Migrations

Migrations run **before** normal operation reconciliation and execute at most once per profile. The ledger records completed migrations by their unique `(id, version)` pair (`version` is an integer `>= 1`).

Every migration specifies `id`, `version`, `target` (which must exist in `targets`), `kind`, and `params`.

| `kind` | Required target format | `params` schema | Behavior |
| --- | --- | --- | --- |
| `importLegacySeedLedger` | Any non-`theme-files` target | `{ "legacyRelativePath": <relativePath>, "deleteAfterImport"?: boolean (default false) }` | Reads a legacy seed ledger (such as `.nix-defaults-seeded.json` under `stateDir`) with `O_NOFOLLOW` and `S_ISREG` checks. Imports previously seeded keys into the `iced-t3` ledger so `seedOnce` and `default` transitions preserve user edits. When `deleteAfterImport` is `true`, unlinks the legacy file after the new ledger commits. |
| `removeKey` | `json-object` | `{ "path": string[] (minItems: 1), "onlyIfValueEquals"?: any }` | Removes the key at `path` once. If `onlyIfValueEquals` is set, removes the key only when the live value canonically equals `onlyIfValueEquals`. |
| `removeRecordEntry` | `json-object` | `{ "path": string[] (minItems: 2), "onlyIfValueEquals"?: any }` | Removes the record entry at `path` once. If `onlyIfValueEquals` is set, removes the entry only when the live entry canonically equals `onlyIfValueEquals`. |

## 10. Crash-Safe Two-Phase Commit, Profile Locking, and Ledger Schema

The reconciler keeps target files, theme files, and its own ledger consistent across concurrent runs and sudden crashes.

### Profile lock coordination

- Acquire an exclusive advisory lock on `<stateDir>/.iced-t3.lock` (`fcntl.flock(LOCK_EX)`) before reading any target file or ledger. Hold the lock until all commits finish.
- Create `<stateDir>` with mode `0700` if absent, and open `.iced-t3.lock` with `O_NOFOLLOW`.

### Two-phase commit protocol

1. **Plan and stage (Phase 1):** Read the ledger and every referenced target file with `O_NOFOLLOW` and `S_ISREG`. Compute all migrations, operation updates, retirements, theme copies, and the next ledger state in memory. Write each modified target file, theme file, and the next ledger to a unique staged file (`.iced-t3-stage.<token>.<index>`) in its destination directory with exact target permissions (`0600` or `0644`), and `fsync` each staged file. Write the commit journal to `.iced-t3-commit.<token>.tmp`, replace it atomically into `.iced-t3-commit.json`, and `fsync` `<stateDir>`.
2. **Commit and finalize (Phase 2):** Replace each staged target and theme file into place with `os.replace`, `fsync` each affected directory, and apply pre-ledger theme removals. Replace the staged ledger into `<stateDir>/.iced-t3-ledger.json`, `fsync` `<stateDir>`, apply post-ledger legacy removals, and unlink `.iced-t3-commit.json`.
3. **Crash recovery:** If a crash happens before `.iced-t3-commit.json` is written, only unreferenced staged files remain and the next run cleans them up safely. If a crash happens after `.iced-t3-commit.json` is written, the next run validates `.iced-t3-commit.json`, rolls forward any remaining replacements or removals, and commits the ledger before starting a new pass.

### Ledger state schema (`<stateDir>/.iced-t3-ledger.json`, mode `0600`)

```json
{
  "schemaVersion": 1,
  "runtimeVersion": "0.1.16",
  "targets": {
    "serverSettings": {
      "relativePath": "settings.json",
      "format": "json-object",
      "permissions": "0600"
    }
  },
  "themeTarget": {
    "targetId": "themes",
    "relativePath": "themes",
    "permissions": "0644",
    "dirPermissions": "0755"
  },
  "units": {
    "[\"serverSettings\",[\"automaticGitFetchInterval\"]]": {
      "target": "serverSettings",
      "path": ["automaticGitFetchInterval"],
      "operationId": "server.automaticGitFetchInterval",
      "mode": "default",
      "strategy": "atomic",
      "retire": "removeKey",
      "expectedPersistedForms": [30000, { "__iced_t3_absent__": true }]
    },
    "[\"serverSettings\",[\"disabledSkills\"]]": {
      "target": "serverSettings",
      "path": ["disabledSkills"],
      "operationId": "server.disabledSkills",
      "mode": "default",
      "strategy": "setMembers",
      "retire": "removeOwnedMembers",
      "expectedPersistedForms": [["example-skill"]],
      "ownedMembers": ["example-skill"],
      "declaredMembers": ["example-skill"]
    }
  },
  "seededUnits": {},
  "legacySeeded": [],
  "themes": {
    "nord-frost": {
      "contentHash": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "mode": "default",
      "retire": "removeFile"
    }
  },
  "completedMigrations": [
    { "id": "import-legacy-nix-defaults", "version": 1 }
  ],
  "createdParents": {}
}
```

Key ledger invariants:

- Unit keys encode `[target, path]` as canonical JSON so paths containing slashes or dots stay unambiguous.
- Every `leaves` operation stores one ledger unit per leaf in `leafUnits`.
- Ledger entries keep `expectedPersistedForms` from the last applied declaration so sparse-save resets and runtime upgrades stay distinguishable.

## 11. Security Invariant

Credentials, API keys, server passwords, OAuth client secrets, agent tokens, and secret environment variables or headers **must never** appear in raw manifests, compiled manifests, Nix store outputs, reconciler ledgers, commit journals, or logs. Nix modules and `t3-oracle` reject plaintext secrets at evaluation and build time. The reconciler also never prints setting values to stdout or stderr.
