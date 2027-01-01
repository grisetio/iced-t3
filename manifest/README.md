# Reconciler manifest contract (v1 and v2)

The Nix modules emit `schemaVersion: 2`. Version 1 remains valid for existing profiles and raw inputs.

- Validate **raw manifests** against `#/$defs/rawManifest` in `schema.json`, or select `rawManifestV1` or `rawManifestV2` explicitly.
- At build time, `t3-oracle` checks server settings against the selected runtime's `t3 policy settings` and `t3 policy check`. The Node 26 codec checks the merged client and Desktop documents, CSS, sidebar layout and keybindings. The top-level schema validates **compiled manifests**.
- At activation, the native reconciler reads the compiled manifest and updates writable profile files. It does not need Node or Python. The v1 adapter supplies missing metadata before planning.

## 1. Raw vs Compiled Manifests and Zero Hardcoded Settings

The reconciler never hardcodes T3 setting names, built-in defaults, or version-specific schemas. All setting metadata comes from the compiled manifest.

| Field | Raw manifest (`#/$defs/rawManifest`) | Compiled manifest (top-level schema) |
| --- | --- | --- |
| `schemaVersion` | Required (`1` or `2`) | Required (`1` or `2`) |
| `runtimeVersion` | Optional (verified if present) | Required (populated from `t3 --version`) |
| `targets` | Required (`minProperties: 1`) | Required (`minProperties: 1`) |
| `operations` | Required (may be `[]`) | Required (may be `[]`) |
| `operations[].expectedPersistedForms` | Optional (normally omitted) | Required (`minItems: 1`) |
| `operations[].leafUnits` | Optional on `leaves`, forbidden otherwise | Required on `leaves` (`minItems: 1`), forbidden otherwise |
| `themes` | Optional (defaults to `{}`) | Required |
| `migrations` | Optional (defaults to `[]`) | Required |
| `defaults` | Optional | Required (extracted from `t3 policy settings`) |
| `nullableAncestors` | Optional in v2 | Required in v2, grouped by target |
| `capabilities` | Optional in v2 | Required in v2 |
| `themes.<id>.background.sizeBytes` | Optional in v2 | Required for each v2 background |

The Draft 2020-12 schema retains its original URI, `https://iced-t3.griset.io/manifest/v1/schema.json`. The version field selects the contract. Adding v2 fields to a v1 document is invalid.

### Consumers and server support

V2 targets can declare `consumer` (`server` or `desktop`) and `persistence` (`sparse` or `dense`). Set `programs.t3.desktop.enable = true` to manage a Desktop profile. A standalone Web server does not read Desktop settings or, by default, client preferences. Use the server seeds `defaultTheme`, `defaultAppearance` and `defaultSidebarRowLayout` instead. To prepare files deliberately for another consumer, set `programs.t3.allowServerOnlyClientSettings = true`. This does not enable Web sync or modify Web assets.

`capabilities.serverClientSettingsSync` is `unsupported` on the current upstream pin and `unknown` on an external runtime. A `supported` build needs both catalog evidence and the `clientSettingsUpdated` binary marker. Explicitly requiring `serverClientSettingsSync` in `runtime.requiredFeatures` requests the marker check for server-only client settings, not for Desktop shell settings. Use `desktop.allowUnknownClientKeys` to allow uncatalogued client keys, not to skip value validation.

`desktop.customFrontend.directory` emits one default-mode `customFrontend` object. The oracle checks that the resolved directory contains its own `index.html`. Freeform declarations must also use default mode so that Desktop can recover from a broken frontend. For the Web server, `lib.withCustomClient { inherit pkgs runtime clientDir; }` replaces the packaged client directory without rewriting the HTML.

## 2. Target Layout, Permissions, and Path Safety

All five standard targets live under one resolved profile root (`stateDir`, normally `<baseDir>/userdata`). Each target declares a `relativePath` under `stateDir`, a `format`, and octal permissions.

| Target ID | Default `relativePath` | `format` | `permissions` | `dirPermissions` | Notes |
| --- | --- | --- | --- | --- | --- |
| `serverSettings` | `settings.json` | `json-object` | `0600` | n/a | Validated against `t3 policy check` |
| `desktopSettings` | `desktop-settings.json` | `json-object` | `0600` | n/a | Desktop shell settings |
| `clientSettings` | `client-settings.json` | `json-object` | `0600` | n/a | UI and client preferences |
| `keybindings` | `keybindings.json` | `json-array` | `0644` | n/a | Array of keybinding rules (max 256) |
| `themes` | `themes` | `theme-files` | `0644` | `0755` | Directory of regular `<id>.json` files |

In v2, `legacyWrapperKey` names a possible old envelope around a flat settings object. The v1 adapter uses `settings` for client preferences unless that name is managed directly. An ambiguous envelope is a conflict, not a reason to discard keys.

Desktop targets use absolute `deferLocks` paths independent of the T3 profile. On Linux the lock is `$XDG_CONFIG_HOME/t3code-v2/SingletonLock` (default `~/.config/t3code-v2/SingletonLock`), and on macOS it is `~/Library/Application Support/t3code-v2/SingletonLock`. Inspect the Chromium symlink without following it. An active or indeterminate lock defers Desktop writes, recovery and migration completion. Server work may proceed when no unresolved journal prevents it. Home Manager watches for Desktop exit and retries a busy lock a bounded number of times.

### Path safety and symlink rejection

- Target IDs must match `^[a-zA-Z][a-zA-Z0-9_-]{0,63}$`.
- `relativePath` (and `importLegacySeedLedger.params.legacyRelativePath`) must be a non-empty relative path. It cannot have a leading or trailing `/`, empty segments (`//`), backslashes (`\`), `.` or `..` segments, or ASCII control characters. Dotfiles such as `.nix-defaults-seeded.json` are valid.
- After normalization, no two targets may map to the same path or to an ancestor and descendant pair.
- Never symlink store files over writable T3 files on disk (`settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`) or over theme files under `themes/`.
- The reconciler opens existing target files, theme files, legacy ledgers, and its own ledger with `O_NOFOLLOW`. It verifies `S_ISREG(st_mode)` for files and `S_ISDIR` for directories, and rejects symlinks in any parent directory under `stateDir`. If it finds a symlink where it expects a regular file or managed directory, it aborts with an error.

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
- No two operations on the same target may share a path or nest one path inside another. For `leaves` operations, this check includes every expanded path in `leafUnits`.
- The sentinel object `{"__iced_t3_absent__": true}` is reserved for `expectedPersistedForms`. Literal `{"__iced_t3_absent__": true}` is forbidden anywhere inside an operation's `value`, including nested objects and arrays.

### Stamped server seeds (v2)

An atomic operation can own a companion timestamp at `stampPath`. A stamp must not overlap any operation, leaf, migration or other stamp on the target. For example, the `defaultTheme` operation has these additional fields:

```json
{
  "stampPath": ["defaultThemeSetAt"],
  "coupledGroup": "appearance-theme",
  "absorbLegacyUnitPaths": [["defaultThemeSetAt"]]
}
```

`absorbLegacyUnitPaths` is an array of segment arrays. Absorb the old standalone unit before retiring obsolete operations. Leave an unchanged legacy `nix:` stamp alone. The optional `dependencyHash` covers the theme id, JSON and background hashes. Updating an asset does not by itself reselect a user's theme.

`defaultAppearance` and `defaultTheme` share the `appearance-theme` group. A changed seed or explicit reset uses the same UTC millisecond stamp for all active members, strictly newer than the greatest timestamp on disk or in the ledger. `defaultSidebarRowLayout` has an independent `defaultSidebarRowLayoutSetAt`. Freeze the chosen timestamps in the journal so recovery replays the same bytes. Retire a default-mode pair only if both the primary value and its stamp still match.

## 4. Three-way reconciliation (`mode: "default"`)

T3 writes server and Desktop shell settings sparsely. When a setting equals its built-in default, T3 can omit the key from disk. A missing key can also mean the user deliberately reset the setting.

Desktop client preferences are **dense**. In v2 the oracle can supply `unsetForms` on an operation or leaf, for example `["locale"]` for `timestampFormat`. Only on first management, with no ledger record or prior seed, these forms count as unset. They do not become ownership evidence in `expectedPersistedForms`. A later reset to `locale` must survive. See the one-time upgrade exception in section 9.

### `expectedPersistedForms` and the absent sentinel

For every operation (and every leaf inside `leafUnits`), `t3-oracle compile` computes `expectedPersistedForms`: the list of canonical JSON representations that T3 may leave on disk for the declared `value`.

- It always includes the canonical `value` itself.
- If `value` equals the runtime's built-in default from `defaults`, `t3-oracle compile` also appends `{"__iced_t3_absent__": true}`.
- If a `providerModelPreferences` value omits `hiddenOptionValues`, `t3-oracle compile` also appends the same value with `"hiddenOptionValues": {}` (see section 6).
- When comparing live disk state to `expectedPersistedForms`, a missing key on disk is represented as `{"__iced_t3_absent__": true}`.

### State transitions for three-way reconciliation (`mode: "default"`)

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
Suppose in T3 `v0.1.17` the user declares `automaticGitFetchInterval: 60000`. That value differs from the built-in default, so `prevForms = [60000]`. Later, the user resets it to the default `30000` in T3, and T3 deletes the key from `settings.json`. On the next activation, `disk` is absent (`{"__iced_t3_absent__": true}`). Because the sentinel is **not** in `prevForms`, Case 6 recognizes a deliberate reset and refuses to reapply `60000`. Conversely, if the user declared `automaticGitFetchInterval: 30000` (matching the default, so `prevForms = [30000, {"__iced_t3_absent__": true}]`), an absent key matches `prevForms` (Case 7). Changing the Nix declaration to `45000` or upgrading T3 then applies the new value.

### Per-leaf `leafUnits` for `strategy: "leaves"`

When an operation uses `strategy: "leaves"`, `t3-oracle compile` flattens the declared object into independent `leafUnits`, each with its own full `path`, leaf `value`, and leaf `expectedPersistedForms`.

For example, `storageCleanup` with `{ "logsAfterDays": 14, "worktreeOnMerge": false }` compiles to two independent leaf units:

- `["storageCleanup", "logsAfterDays"]`: `value: 14`, `expectedPersistedForms: [14]`
- `["storageCleanup", "worktreeOnMerge"]`: `value: false`, `expectedPersistedForms: [false, {"__iced_t3_absent__": true}]`

The reconciler handles, records, and retires each leaf unit independently:

- Editing `storageCleanup.logsAfterDays` in the T3 UI marks only that leaf diverged.
- An update to `storageCleanup.worktreeOnMerge` in Nix applies without overwriting `storageCleanup.logsAfterDays`.
- Removing only `worktreeOnMerge` from the Nix object retires only that leaf.
- When the reconciler retires every key inside a parent object it created for `leaves`, it removes that parent only if no user keys remain inside it.

### Retirement semantics

When an operation or leaf unit present in the previous ledger is no longer declared in the new manifest:

- **`mode: "default"`:** Check whether the current disk value matches the ledger's stored `expectedPersistedForms`. If it matches, run `retire`. If the user modified it, remove the entry from the ledger and leave the user's value on disk.
- **`mode: "enforce"`:** Run `retire` unconditionally on previously owned keys, entries, or members, then remove the entry from the ledger.
- **`mode: "seedOnce"`:** Never retired (`retire` is always `"none"`). Keep the seeded record so a re-added `seedOnce` operation does not overwrite user data.
- **`removeKey`:** Delete the key at `path` (or leaf `path`).
- **`removeEntryIfOwned` (`recordEntry`):** Delete the entire record entry at `path` (such as `mcpServers.github` or `providerInstances.codex`) if the reconciler owns it. For `mode: "default"`, delete it only if disk still matches `expectedPersistedForms`.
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

- **Whole object:** `path: ["providerModelPreferences"]` with `strategy: "atomic"` (for `null`, `{}`, or a full object) or `strategy: "leaves"` (for a non-empty object that maps each `<id>` to the record below). With `"atomic"`, it replaces every instance's preferences, including ones T3 saved for instances Nix does not declare.
- **Per instance:** `path: ["providerModelPreferences", "<id>"]` with `strategy: "recordEntry"` and a record as its value. The Nix modules compile `programs.t3.providers.<id>.{hiddenModels,hiddenOptionValues,modelOrder}` this way so entries for other instances survive activation and retirement. `retire: "removeEntryIfOwned"` removes only the owned entry.

Each instance's record has this shape, with no other keys:

```json
{
  "hiddenModels": ["gpt-5-mini"],
  "modelOrder": ["gpt-6-luna"],
  "hiddenOptionValues": { "gpt-6-luna": { "reasoningEffort": ["minimal"] } }
}
```

`hiddenModels` and `modelOrder` are required string arrays. `hiddenOptionValues` is optional and maps model names to option ids to arrays of hidden choice ids. Model names, option ids, and choice ids must not be blank, but any of the maps and arrays may be empty. Only runtimes with the `hiddenOptionValues` feature marker accept the field. Upstream T3 rejects it even as `{}`, so `programs.t3.providers.<id>` emits it only when it hides something.

A runtime with this feature reads a missing `hiddenOptionValues` as `{}` and writes `"hiddenOptionValues": {}` into the entry the next time it saves settings. That is not a user edit, so when a declared record omits the field, `expectedPersistedForms` accepts both forms:

```json
[
  { "hiddenModels": ["gpt-5-mini"], "modelOrder": [] },
  { "hiddenModels": ["gpt-5-mini"], "hiddenOptionValues": {}, "modelOrder": [] }
]
```

A whole-object value gets one extra form, with `{}` added to every record that omits the field. `value` itself never changes, and a record that declares `hiddenOptionValues` has no extra form.

The two shapes overlap, so one manifest cannot use both. T3 rejects a policy that locks `providerModelPreferences.<id>` ("inside a setting that can be empty"), so `t3-oracle` combines every per-instance entry into one `providerModelPreferences` value for `t3 policy check`.

### Null ancestors

V2 lists the permitted paths by target, for example `"nullableAncestors": {"serverSettings": [["providerModelPreferences"]]}`. The v1 adapter derives those server paths from dotted defaults with `{"hasDefault": true, "value": null}`. Reads, retirement and `removeRecordEntry` migrations see entries below those null ancestors as absent. The first write replaces the null with an object. Any other non-object ancestor is a conflict.

By contrast, preference objects in `clientSettings` (`client-settings.json`) default to `{}` when unset. Do not conflate the two targets.

## 7. Keybindings Normalization and Conflict Semantics

The `keybindings` target (`keybindings.json`) has `format: "json-array"`, `permissions: "0644"`, and operations using `strategy: "keybindingRules"` with `path: []`.

- `value` is an array of at most **256** rule objects, each matching `{ "key": non-empty string, "command": non-empty string, "when"?: non-empty string }` with no extra keys.
- **Canonical identity:** two rules represent the same binding if they have the same normalized `key`, the same `command`, and the same normalized `when` clause:
  - Normalize `key` by trimming whitespace, lowercasing all tokens, and sorting modifier tokens in canonical order (`mod`, `ctrl`, `alt`, `shift`, `meta`) before the primary key token. The v2 codec rejects incomplete shortcuts such as `ctrl+` and unsupported multi-chord sequences.
  - Normalize `when` by trimming leading and trailing whitespace and collapsing internal whitespace. Treat an absent `when` as distinct from a non-empty `when`.
- **Conflicts and startup backfill:** T3 loads `keybindings.json` at startup and backfills built-in default bindings that are not overridden. The reconciler must:
  - Preserve user-authored rules already present in `keybindings.json`.
  - Deduplicate by canonical identity so repeated runs never append duplicate rules.
  - Record only reconciler-added rules in `ownedMembers` so `retire: "removeOwnedMembers"` removes only rules owned by `iced-t3` and never deletes user bindings.
  - Enforce the 256-entry cap after merging user and managed rules. Abort before writing if the merged array exceeds 256 entries.

## 8. Themes Management

Custom themes live in the `themes` target (`<stateDir>/themes`, `format: "theme-files"`, file permissions `0644`, directory permissions `0755`).

- The reconciler copies each declared theme from `sourcePath` as a **regular file** at `<stateDir>/themes/<id>.json` after checking that the source bytes match `contentHash` (SHA-256). It never creates a symlink to the Nix store.
- Theme IDs must match `^[a-z0-9][a-z0-9-]{0,47}$` and must not collide with any of T3's **14 reserved built-in theme IDs**:
  `system`, `light`, `dark`, `t3-code`, `t3-chat`, `grove`, `ocean`, `ember`, `iris`, `t3-chat-dark`, `t3-grove`, `t3-ocean`, `t3-ember`, `t3-iris`.
- Hard limits: at most **32** custom themes and at most **2 MiB** (`2097152` bytes) total theme JSON across all declared themes.
- Default `mode` is `"enforce"`. Default `retire` is `"removeFile"` for `"enforce"` and `"default"`, and `"none"` for `"seedOnce"`. The schema rejects `mode: "seedOnce"` with `retire: "removeFile"`.
- For `mode: "default"`, the reconciler compares the SHA-256 hash of `<stateDir>/themes/<id>.json` against the ledger's recorded `contentHash` to detect user edits before updating or retiring.

In v2, supply either `themes.<id>.css` or `cssFile` alongside `source` or `settings`. CSS becomes part of the JSON before hashing. The oracle rejects remote loads and CSS longer than 100,000 characters. Reserved IDs and format limits come from the upstream catalog.

A `background` has `extension`, `sourcePath` and `contentHash` in raw input. The oracle verifies the file signature and SHA-256, measures the file, rejects images over 16 MiB and adds `sizeBytes`. The theme target must declare `"themeBackgroundPrecedence": ["webp", "png", "jpg", "jpeg"]`. In default mode a user change to either the JSON or image protects the entire bundle. Remove an old owned extension before ledger commit. An unowned higher-priority image that would shadow the new image is a conflict. Never remove an unowned file.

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

Migrations run **before** operation reconciliation and execute at most once per profile. The ledger records each completed migration by its unique `(id, version)` pair (`version` is an integer `>= 1`).

Every migration specifies `id`, `version`, `target` (which must exist in `targets`), `kind`, and `params`.

| `kind` | Required target format | `params` schema | Behavior |
| --- | --- | --- | --- |
| `importLegacySeedLedger` | Any non-`theme-files` target | `{ "legacyRelativePath": <relativePath>, "deleteAfterImport"?: boolean (default false) }` | Reads a legacy seed ledger (such as `.nix-defaults-seeded.json` under `stateDir`) with `O_NOFOLLOW` and `S_ISREG` checks. Imports previously seeded keys into the `iced-t3` ledger so `seedOnce` and `default` transitions preserve user edits. When `deleteAfterImport` is `true`, unlinks the legacy file after the new ledger commits. |
| `removeKey` | `json-object` | `{ "path": string[] (minItems: 1), "onlyIfValueEquals"?: any }` | Removes the key at `path` once. If `onlyIfValueEquals` is set, removes the key only when the live value canonically equals `onlyIfValueEquals`. |
| `removeRecordEntry` | `json-object` | `{ "path": string[] (minItems: 2), "onlyIfValueEquals"?: any }` | Removes the record entry at `path` once. If `onlyIfValueEquals` is set, removes the entry only when the live entry canonically equals `onlyIfValueEquals`. |
| `reconcileDenseDefaults` (v2) | Dense `json-object` | `{ "target": "clientSettings", "paths"?: string[][] }` | Reconsiders matching built-in values at previously tracked default-mode paths once. Both target fields must agree. |

The reserved migration `reconcile-dense-defaults`, version 1, defaults on when client preferences include default-mode operations. On upgrade, a v1 profile cannot distinguish an untouched built-in value from a reset to that value. This migration may replace that reset once. Review affected paths with `iced-t3 diff` and set `programs.t3.clientSettings.migrateDenseDefaults = false` to preserve them. Seeded and legacy-seeded units are excluded. Record completion even on fresh eligible profiles, but never while the target is deferred.

## 10. Crash-Safe Two-Phase Commit, Profile Locking, and Ledger Schema

The reconciler keeps target files, theme files, and its own ledger consistent across concurrent runs and sudden crashes.

### Profile lock coordination

- Acquire an exclusive advisory lock on `<stateDir>/.iced-t3.lock` (`fcntl.flock(LOCK_EX)`) before reading any target file or ledger. Hold the lock until all commits finish.
- Create `<stateDir>` with mode `0700` if absent, and open `.iced-t3.lock` with `O_NOFOLLOW`.

If configured, pass `--server-owner-db` to activation, apply, adopt and exec. Hold the SQLite guard with the profile lock through recovery and commit. Release both before starting the server.

### Two-phase commit protocol

1. **Plan and stage (Phase 1):** Read the ledger and every referenced target file with `O_NOFOLLOW` and `S_ISREG`. Compute all migrations, operation updates, retirements, theme copies, and the next ledger in memory. Write each modified target file, theme file, and the next ledger to a unique staged file (`.iced-t3-stage.<token>.<index>`) in its destination directory with the target permissions (`0600` or `0644`), then `fsync` each staged file. Write the commit journal to `.iced-t3-commit.<token>.tmp`, rename it atomically to `.iced-t3-commit.json`, and `fsync` `<stateDir>`.
2. **Commit and finalize (Phase 2):** Atomically rename each staged target and theme file into place, `fsync` each affected directory, and apply pre-ledger theme removals. Replace the staged ledger into `<stateDir>/.iced-t3-ledger.json`, `fsync` `<stateDir>`, apply post-ledger legacy removals, and unlink `.iced-t3-commit.json`.
3. **Crash recovery:** If a crash occurs before the reconciler writes `.iced-t3-commit.json`, only unreferenced staged files remain, and the next run cleans them up. If a crash occurs after `.iced-t3-commit.json` is in place, the next run validates the journal, rolls forward any remaining replacements or removals, and commits the ledger before starting a new pass.

### Ledger state schema (`<stateDir>/.iced-t3-ledger.json`, mode `0600`)

Manifest and ledger versions are independent. Read both generations of ledgers and journals. Emit a v1 ledger and journal with only v1 target fields if all active, historical and deferred state fits. Otherwise emit v2, including for Desktop lock metadata (`deferLocks`) on targets with owned state, companion stamps, background ownership, or retained deferred work. Commit journals emit v2 whenever any staged replacement or removal touches a target with `deferLocks`, independently of the resulting ledger version. Older reconcilers must reject v2 rather than lose that state. This is a v1 example:

```json
{
  "schemaVersion": 1,
  "runtimeVersion": "0.1.17",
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

Credentials, API keys, server passwords, OAuth secrets, agent tokens, and secret environment variables or headers **must never** appear in raw manifests, compiled manifests, outputs in `/nix/store`, reconciler ledgers, commit journals, or logs. Nix modules and `t3-oracle` reject plaintext secrets at evaluation and build time. The reconciler also never prints setting values to stdout or stderr.

The module and public library use one evaluation guard driven by `data/secret-rules.json`. Test every allow and reject fixture through both entry points with `nix eval --raw .#checks.x86_64-linux.secret-corpus.text`.
