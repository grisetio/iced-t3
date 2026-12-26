import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(SCRIPT_DIR, "..", "..");
const PR58867_MARKERS = ["clientSettingsUpdated", "SparseClientSettings"];
const DESKTOP_BOOKKEEPING_KEYS = new Set([
  "mainWindowBounds",
  "mainWindowMaximized",
  "updateChannelConfiguredByUser",
]);
const DESKTOP_ONLY_UI_CLIENT_KEYS = new Set([
  "confirmQuit",
  "threadPopoutWindowsEnabled",
]);

function parseArgs(argv) {
  const options = {
    sourceDir: null,
    upstreamJson: path.join(REPO_ROOT, "releases", "upstream.json"),
    factsOut: path.join(REPO_ROOT, "releases", "upstream.facts.json"),
    codecOut: path.join(REPO_ROOT, "releases", "upstream.codec.mjs"),
    depsDir: null,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    const next = argv[i + 1];
    if (arg === "--source-dir" && next) {
      options.sourceDir = path.resolve(next);
      i += 1;
    } else if (arg === "--upstream-json" && next) {
      options.upstreamJson = path.resolve(next);
      i += 1;
    } else if (arg === "--facts-out" && next) {
      options.factsOut = path.resolve(next);
      i += 1;
    } else if (arg === "--codec-out" && next) {
      options.codecOut = path.resolve(next);
      i += 1;
    } else if (arg === "--deps-dir" && next) {
      options.depsDir = path.resolve(next);
      i += 1;
    } else {
      throw new Error(`Unknown or incomplete argument: ${arg}`);
    }
  }
  return options;
}

function resolveNodeModulesDir(explicitDir) {
  const candidates = [];
  if (explicitDir) {
    candidates.push(
      path.basename(explicitDir) === "node_modules"
        ? explicitDir
        : path.join(explicitDir, "node_modules"),
    );
  }
  candidates.push(path.join(SCRIPT_DIR, "node_modules"));
  if (process.env.NODE_PATH) {
    for (const entry of process.env.NODE_PATH.split(path.delimiter)) {
      if (entry) candidates.push(path.resolve(entry));
    }
  }
  for (const dir of candidates) {
    if (
      fs.existsSync(path.join(dir, "esbuild", "lib", "main.js")) &&
      fs.existsSync(path.join(dir, "effect", "package.json"))
    ) {
      return dir;
    }
  }
  throw new Error(
    "Missing dependencies (effect, esbuild). Install them in tools/catalog-extractor or pass --deps-dir <dir>.",
  );
}

function sortKeysDeep(value) {
  if (Array.isArray(value)) {
    return value.map(sortKeysDeep);
  }
  if (value !== null && typeof value === "object") {
    const sorted = {};
    for (const key of Object.keys(value).sort()) {
      const child = value[key];
      if (child !== undefined) {
        sorted[key] = sortKeysDeep(child);
      }
    }
    return sorted;
  }
  return value;
}

function makeWorkspacePlugin(sourceDir) {
  return {
    name: "t3-workspace-resolver",
    setup(build) {
      build.onResolve({ filter: /^@t3tools\/contracts$/ }, () => ({
        path: path.join(sourceDir, "packages", "contracts", "src", "index.ts"),
      }));
      build.onResolve({ filter: /^@t3tools\/contracts\/(.+)$/ }, (args) => ({
        path: path.join(
          sourceDir,
          "packages",
          "contracts",
          "src",
          `${args.path.slice("@t3tools/contracts/".length)}.ts`,
        ),
      }));
      build.onResolve({ filter: /^@t3tools\/shared\/(.+)$/ }, (args) => ({
        path: path.join(
          sourceDir,
          "packages",
          "shared",
          "src",
          `${args.path.slice("@t3tools/shared/".length)}.ts`,
        ),
      }));
    },
  };
}

function unwrapOptionalUndefined(ast) {
  if (ast._tag === "Union" && Array.isArray(ast.types)) {
    const nonUndefined = ast.types.filter((t) => t._tag !== "Undefined");
    if (nonUndefined.length === 1) {
      return nonUndefined[0];
    }
  }
  return ast;
}

function extractNumericBounds(checks) {
  let isInteger = false;
  let min;
  let max;
  if (!Array.isArray(checks)) {
    return { isInteger, min, max };
  }
  for (const check of checks) {
    const constraint = check?.annotations?.arbitraryConstraint;
    const expected = check?.annotations?.expected;
    if (constraint?.number === "integer" || expected === "an integer") {
      isInteger = true;
    }
    if (typeof constraint?.minimum === "number") {
      min = constraint.minimum;
    }
    if (typeof constraint?.maximum === "number") {
      max = constraint.maximum;
    }
  }
  return { isInteger, min, max };
}

function extractStringBounds(checks) {
  let minLength;
  let maxLength;
  if (!Array.isArray(checks)) {
    return { minLength, maxLength };
  }
  for (const check of checks) {
    const constraint = check?.annotations?.arbitraryConstraint;
    if (typeof constraint?.minLength === "number") {
      minLength = constraint.minLength;
    }
    if (typeof constraint?.maxLength === "number") {
      maxLength = constraint.maxLength;
    }
  }
  return { minLength, maxLength };
}

function collectLiteralValues(ast) {
  if (ast._tag === "Literal") {
    return [ast.literal];
  }
  if (ast._tag === "Union" && Array.isArray(ast.types)) {
    const values = [];
    for (const member of ast.types) {
      const inner = collectLiteralValues(member);
      if (inner === null) return null;
      values.push(...inner);
    }
    return values;
  }
  return null;
}

function describeClientFieldSchema(field) {
  const ast = unwrapOptionalUndefined(field.ast);
  if (ast._tag === "Boolean") {
    return { type: "boolean" };
  }
  if (ast._tag === "String") {
    const { minLength, maxLength } = extractStringBounds(ast.checks);
    const out = { type: "string" };
    if (minLength !== undefined) out.min = minLength;
    if (maxLength !== undefined) out.max = maxLength;
    return out;
  }
  if (ast._tag === "Number") {
    const { isInteger, min, max } = extractNumericBounds(ast.checks);
    const out = { type: isInteger ? "integer" : "number" };
    if (min !== undefined) out.min = min;
    if (max !== undefined) out.max = max;
    return out;
  }
  if (ast._tag === "Arrays") {
    return { type: "array" };
  }
  if (ast._tag === "Objects") {
    return { type: "object" };
  }
  if (ast._tag === "Union" && Array.isArray(ast.types)) {
    const directLiterals = collectLiteralValues(ast);
    if (directLiterals !== null) {
      const unique = [...new Set(directLiterals)];
      const hasLegacyBoolean = ast.types.some((t) => Array.isArray(t.encoding) && t.encoding.length > 0);
      return {
        type: hasLegacyBoolean ? "enum|boolean" : "enum",
        enum: unique,
      };
    }
    const tags = new Set(ast.types.map((t) => t._tag));
    if (tags.size === 2 && tags.has("String") && tags.has("Null")) {
      return { type: "string|null" };
    }
    if (tags.size === 2 && tags.has("Number") && tags.has("Null")) {
      return { type: "number|null" };
    }
    if (tags.size === 2 && tags.has("Objects") && tags.has("Null")) {
      return { type: "object|null" };
    }
    if ([...tags].every((tag) => tag === "Objects")) {
      return { type: "object" };
    }
    return { type: "union" };
  }
  return { type: "unknown" };
}

function readText(filePath) {
  return fs.readFileSync(filePath, "utf8");
}

function scanDirectoryForMarkers(dirPath, markers) {
  const found = new Set();
  if (!fs.existsSync(dirPath)) return found;
  const stack = [dirPath];
  while (stack.length > 0) {
    const current = stack.pop();
    const entries = fs.readdirSync(current, { withFileTypes: true });
    for (const entry of entries) {
      const fullPath = path.join(current, entry.name);
      if (entry.isDirectory()) {
        if (entry.name === "node_modules" || entry.name === "dist") continue;
        stack.push(fullPath);
      } else if (
        entry.isFile() &&
        entry.name.endsWith(".ts") &&
        !entry.name.endsWith(".test.ts")
      ) {
        const text = readText(fullPath);
        for (const marker of markers) {
          if (text.includes(marker)) {
            found.add(marker);
          }
        }
      }
    }
  }
  return found;
}

function stripJsComments(text) {
  return text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
}

function extractRegexStringList(text, regex, label) {
  const match = regex.exec(text);
  if (!match) {
    throw new Error(`Failed to extract ${label} from upstream source`);
  }
  const body = stripJsComments(match[1]);
  const items = [];
  const itemRegex = /"([^"]+)"/g;
  let itemMatch;
  while ((itemMatch = itemRegex.exec(body)) !== null) {
    items.push(itemMatch[1]);
  }
  return items;
}

function extractIntegerConstant(text, name) {
  const regex = new RegExp(`(?:export\\s+)?const\\s+${name}\\s*=\\s*([0-9_ *+]+);`);
  const match = regex.exec(text);
  if (!match) {
    throw new Error(`Failed to extract integer constant ${name}`);
  }
  const expr = match[1].replaceAll("_", "").trim();
  if (/^\d+$/.test(expr)) {
    return Number.parseInt(expr, 10);
  }
  const parts = expr.split("*").map((part) => part.trim());
  if (parts.every((part) => /^\d+$/.test(part))) {
    return parts.reduce((acc, part) => acc * Number.parseInt(part, 10), 1);
  }
  throw new Error(`Unsupported constant expression for ${name}: ${expr}`);
}

function extractDeprecatedClientKeys(settingsSource) {
  const deprecated = new Set();
  const blockMatch = /export const ClientSettingsSchema = Schema\.Struct\(\{([\s\S]*?)\n\}\);/.exec(
    settingsSource,
  );
  if (!blockMatch) return deprecated;
  const lines = blockMatch[1].split("\n");
  let sawDeprecatedHint = false;
  for (const line of lines) {
    const trimmed = line.trim();
    if (trimmed.startsWith("//") || trimmed.startsWith("/*") || trimmed.startsWith("*")) {
      if (/\b(?:retired|superseded|deprecated)\b/i.test(trimmed)) {
        sawDeprecatedHint = true;
      }
      continue;
    }
    const keyMatch = /^([A-Za-z][A-Za-z0-9_]*)\s*:/.exec(trimmed);
    if (keyMatch) {
      if (sawDeprecatedHint) {
        deprecated.add(keyMatch[1]);
      }
      sawDeprecatedHint = false;
    } else if (trimmed === "") {
      sawDeprecatedHint = false;
    }
  }
  return deprecated;
}

function extractProviderDriverFacts(settingsSource) {
  const defaultDisabledDrivers = extractRegexStringList(
    settingsSource,
    /const DEFAULT_DISABLED_PROVIDER_DRIVERS[\s\S]*?\[([\s\S]*?)\]/,
    "DEFAULT_DISABLED_PROVIDER_DRIVERS",
  ).sort();

  const defaultEnabledInstances = extractRegexStringList(
    settingsSource,
    /const DEFAULT_ENABLED_DEFAULT_INSTANCES[\s\S]*?\[([\s\S]*?)\]/,
    "DEFAULT_ENABLED_DEFAULT_INSTANCES",
  ).sort();

  const alwaysDisabledDrivers = [];
  const resolveMatch = /export const resolveProviderInstanceEnabled[\s\S]*?^};/m.exec(
    settingsSource,
  );
  if (resolveMatch) {
    const driverCheckRegex = /instance\.driver\s*===\s*"([^"]+)"\)\s*return\s+false;/g;
    let m;
    while ((m = driverCheckRegex.exec(resolveMatch[0])) !== null) {
      alwaysDisabledDrivers.push(m[1]);
    }
  }
  alwaysDisabledDrivers.sort();

  return {
    alwaysDisabledDrivers,
    defaultDisabledDrivers,
    defaultEnabledInstances,
  };
}

function extractDesktopSettingsFacts(sourceDir, mod) {
  const desktopSource = readText(
    path.join(sourceDir, "apps", "desktop", "src", "settings", "DesktopAppSettings.ts"),
  );
  const linuxSecretSource = readText(
    path.join(sourceDir, "apps", "desktop", "src", "linuxSecretStorage.ts"),
  );

  const defaultPort = extractIntegerConstant(desktopSource, "DEFAULT_TAILSCALE_SERVE_PORT");
  const minWindowMatch =
    /export const MIN_MAIN_WINDOW_SIZE = \{\s*width:\s*(\d+),\s*height:\s*(\d+),?\s*\}/m.exec(
      desktopSource,
    );
  if (!minWindowMatch) {
    throw new Error("Failed to extract MIN_MAIN_WINDOW_SIZE from DesktopAppSettings.ts");
  }
  const minWidth = Number.parseInt(minWindowMatch[1], 10);
  const minHeight = Number.parseInt(minWindowMatch[2], 10);

  const linuxStoreMatch = /export type LinuxPasswordStorePreference =([\s\S]*?);/.exec(
    linuxSecretSource,
  );
  if (!linuxStoreMatch) {
    throw new Error("Failed to extract LinuxPasswordStorePreference from linuxSecretStorage.ts");
  }
  const linuxPasswordStoreEnum = extractRegexStringList(
    linuxStoreMatch[1],
    /([\s\S]*)/,
    "LinuxPasswordStorePreference",
  );

  const updateChannelEnum = collectLiteralValues(mod.DesktopUpdateChannelSchema.ast);
  const serverExposureModeEnum = collectLiteralValues(mod.DesktopServerExposureModeSchema.ast);

  const defaultsBlockMatch =
    /export const DEFAULT_DESKTOP_SETTINGS: DesktopSettings = \{([\s\S]*?)\};/.exec(desktopSource);
  if (!defaultsBlockMatch) {
    throw new Error("Failed to extract DEFAULT_DESKTOP_SETTINGS from DesktopAppSettings.ts");
  }
  const parsedDefaults = {};
  for (const line of defaultsBlockMatch[1].split("\n")) {
    const trimmed = line.trim();
    const entryMatch = /^([A-Za-z][A-Za-z0-9_]*)\s*:\s*([^,]+),?$/.exec(trimmed);
    if (!entryMatch) continue;
    const [, key, rawVal] = entryMatch;
    if (rawVal === "null") parsedDefaults[key] = null;
    else if (rawVal === "true") parsedDefaults[key] = true;
    else if (rawVal === "false") parsedDefaults[key] = false;
    else if (rawVal === "DEFAULT_TAILSCALE_SERVE_PORT") parsedDefaults[key] = defaultPort;
    else if (rawVal === "DEFAULT_LINUX_PASSWORD_STORE") {
      parsedDefaults[key] = mod.DEFAULT_LINUX_PASSWORD_STORE;
    } else if (/^"[^"]*"$/.test(rawVal)) {
      parsedDefaults[key] = JSON.parse(rawVal);
    } else if (/^\d+$/.test(rawVal)) {
      parsedDefaults[key] = Number.parseInt(rawVal, 10);
    }
  }

  const schemaMeta = {
    customFrontend: { type: "object|null" },
    linuxPasswordStore: { enum: linuxPasswordStoreEnum, type: "enum" },
    localEnvironmentEnabled: { type: "boolean" },
    mainWindowBounds: { minHeight, minWidth, type: "object|null" },
    mainWindowMaximized: { type: "boolean" },
    serverExposureMode: { enum: serverExposureModeEnum, type: "enum" },
    tailscaleServeEnabled: { type: "boolean" },
    tailscaleServePort: { max: 65535, min: 1, type: "integer" },
    updateChannel: { enum: updateChannelEnum, type: "enum" },
    updateChannelConfiguredByUser: { type: "boolean" },
    wslBackendEnabled: { type: "boolean" },
    wslDistro: { type: "string|null" },
    wslOnly: { type: "boolean" },
  };

  const desktopSettings = {};
  for (const key of Object.keys(parsedDefaults).sort()) {
    const meta = schemaMeta[key];
    if (!meta) {
      throw new Error(`Unhandled DesktopSettings key: ${key}`);
    }
    const entry = {
      default: parsedDefaults[key],
      ...meta,
      reach: "desktop-only",
    };
    if (DESKTOP_BOOKKEEPING_KEYS.has(key)) {
      entry.bookkeeping = true;
    }
    desktopSettings[key] = entry;
  }

  return {
    desktopSettings,
    linuxPasswordStoreEnum,
    minWindowSize: { height: minHeight, width: minWidth },
  };
}

function buildCodecSource(metadata, desktopMeta) {
  return `
import fs from "node:fs";
import * as Schema from "effect/Schema";
import { ClientSettingsSchema } from "@t3tools/contracts/settings";
import { DesktopServerExposureModeSchema, DesktopUpdateChannelSchema } from "@t3tools/contracts/ipc";
import { KeybindingRule, MAX_KEYBINDINGS_COUNT } from "@t3tools/contracts/keybindings";
import { THEME_CSS_MAX_LENGTH } from "@t3tools/contracts/server";
import { themeCssLoadsRemoteFiles } from "@t3tools/shared/themeCss";
import { sidebarRowLayoutProblem } from "@t3tools/shared/sidebarRowLayout";
import { compileResolvedKeybindingRule } from "@t3tools/shared/keybindings";
import { isValidDistroName } from "${desktopMeta.wslPathParsingImport}";

const META = ${JSON.stringify(metadata)};
const LINUX_PASSWORD_STORES = new Set(${JSON.stringify(desktopMeta.linuxPasswordStoreEnum)});
const MIN_WIN_WIDTH = ${desktopMeta.minWindowSize.width};
const MIN_WIN_HEIGHT = ${desktopMeta.minWindowSize.height};
const CLIENT_KEYS = new Set(Object.keys(ClientSettingsSchema.fields));
const DESKTOP_KEYS = new Set(${JSON.stringify(desktopMeta.desktopKeys)});
const KEYBINDING_RULE_KEYS = new Set(["key", "command", "when"]);

const decodeClientExit = Schema.decodeUnknownExit(ClientSettingsSchema);
const decodeKeybindingRuleExit = Schema.decodeUnknownExit(KeybindingRule);
const decodeUpdateChannelExit = Schema.decodeUnknownExit(DesktopUpdateChannelSchema);
const decodeExposureModeExit = Schema.decodeUnknownExit(DesktopServerExposureModeSchema);

function isPlainObject(value) {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function describeAstExpected(ast) {
  if (!ast || typeof ast !== "object") return "valid value";
  switch (ast._tag) {
    case "String":
      return "string";
    case "Number":
      return "number";
    case "Boolean":
      return "boolean";
    case "Null":
      return "null";
    case "Undefined":
      return "undefined";
    case "Literal":
      return JSON.stringify(ast.literal);
    case "Arrays":
      return "array";
    case "Objects":
      return "object";
    case "TemplateLiteral":
      return "matching template string";
    case "Union": {
      const parts = [];
      for (const member of ast.types || []) {
        if (member._tag === "Undefined") continue;
        const text = describeAstExpected(member);
        if (!parts.includes(text)) parts.push(text);
      }
      if (parts.length > 20) return \`one of \${parts.length} allowed values\`;
      return parts.length > 0 ? parts.join(" | ") : "valid union value";
    }
    default:
      return "valid value";
  }
}

function formatPath(segments) {
  return segments.length > 0 ? segments.map(String).join(".") : "<root>";
}

function collectSafeIssueMessages(issue, prefix, out) {
  if (!issue || typeof issue !== "object") {
    out.push(\`\${formatPath(prefix)}: invalid value\`);
    return;
  }
  switch (issue._tag) {
    case "Composite": {
      if (Array.isArray(issue.issues) && issue.issues.length > 0) {
        for (const child of issue.issues) {
          collectSafeIssueMessages(child, prefix, out);
        }
        return;
      }
      out.push(\`\${formatPath(prefix)}: expected \${describeAstExpected(issue.ast)}\`);
      return;
    }
    case "Pointer": {
      const nextPrefix = [...prefix, ...(Array.isArray(issue.path) ? issue.path : [])];
      collectSafeIssueMessages(issue.issue, nextPrefix, out);
      return;
    }
    case "Encoding": {
      collectSafeIssueMessages(issue.issue, prefix, out);
      return;
    }
    case "Filter": {
      const expected = issue.filter?.annotations?.expected;
      if (typeof expected === "string" && expected.length > 0) {
        out.push(\`\${formatPath(prefix)}: expected \${expected}\`);
        return;
      }
      if (issue.issue) {
        collectSafeIssueMessages(issue.issue, prefix, out);
        return;
      }
      out.push(\`\${formatPath(prefix)}: constraint failed\`);
      return;
    }
    case "AnyOf": {
      if (Array.isArray(issue.issues) && issue.issues.length > 0) {
        const sub = [];
        for (const child of issue.issues) {
          collectSafeIssueMessages(child, prefix, sub);
        }
        if (sub.length > 0) {
          out.push(sub[0]);
          return;
        }
      }
      out.push(\`\${formatPath(prefix)}: expected \${describeAstExpected(issue.ast)}\`);
      return;
    }
    case "MissingKey": {
      out.push(\`\${formatPath(prefix)}: missing required key\`);
      return;
    }
    case "UnexpectedKey": {
      out.push(\`\${formatPath(prefix)}: unexpected key\`);
      return;
    }
    case "InvalidType": {
      out.push(\`\${formatPath(prefix)}: expected \${describeAstExpected(issue.ast)}\`);
      return;
    }
    case "InvalidValue": {
      const msg = typeof issue.message === "string" && issue.message.length > 0 ? issue.message : "invalid value";
      out.push(\`\${formatPath(prefix)}: \${msg}\`);
      return;
    }
    default: {
      out.push(\`\${formatPath(prefix)}: invalid value\`);
    }
  }
}

function safeErrorsFromExit(exit) {
  const err = exit?.cause?.reasons?.[0]?.error;
  const messages = [];
  if (err && err.issue) {
    collectSafeIssueMessages(err.issue, [], messages);
  }
  const unique = [...new Set(messages)];
  return unique.length > 0 ? unique : ["Validation failed"];
}

function validateClient(payload, strict) {
  if (!isPlainObject(payload)) {
    return { ok: false, errors: ["Expected a JSON object for client settings"] };
  }
  let target = payload;
  if (Object.hasOwn(payload, "settings") && Object.keys(payload).length === 1) {
    if (!isPlainObject(payload.settings)) {
      return { ok: false, errors: ["settings: expected object"] };
    }
    target = payload.settings;
  }
  const errors = [];
  if (strict) {
    for (const key of Object.keys(target)) {
      if (!CLIENT_KEYS.has(key)) {
        errors.push(\`Unknown client setting key: \${key}\`);
      }
    }
  }
  const exit = decodeClientExit(target);
  if (exit._tag === "Failure") {
    errors.push(...safeErrorsFromExit(exit));
  }
  return errors.length === 0 ? { ok: true } : { ok: false, errors };
}

function validateCustomFrontend(value, strict) {
  if (value === null) return [];
  if (!isPlainObject(value)) {
    return ["customFrontend: expected null or object"];
  }
  const keys = Object.keys(value);
  const hasDir = typeof value.directory === "string" && value.directory.length > 0;
  const hasServer =
    typeof value.server === "string" &&
    value.server.length > 0 &&
    typeof value.publicKey === "string" &&
    value.publicKey.length > 0;
  if (hasDir && !Object.hasOwn(value, "server") && !Object.hasOwn(value, "publicKey")) {
    if (strict && keys.some((k) => k !== "directory")) {
      return ["customFrontend: unexpected key"];
    }
    return [];
  }
  if (hasServer && !Object.hasOwn(value, "directory")) {
    if (strict && keys.some((k) => k !== "server" && k !== "publicKey")) {
      return ["customFrontend: unexpected key"];
    }
    return [];
  }
  return ["customFrontend: expected { directory } or { server, publicKey } with non-empty strings"];
}

function validateDesktop(payload, strict) {
  if (!isPlainObject(payload)) {
    return { ok: false, errors: ["Expected a JSON object for desktop settings"] };
  }
  const errors = [];
  for (const [key, value] of Object.entries(payload)) {
    if (!DESKTOP_KEYS.has(key)) {
      if (strict) {
        errors.push(\`Unknown desktop setting key: \${key}\`);
      }
      continue;
    }
    switch (key) {
      case "customFrontend":
        errors.push(...validateCustomFrontend(value, strict));
        break;
      case "localEnvironmentEnabled":
      case "mainWindowMaximized":
      case "tailscaleServeEnabled":
      case "updateChannelConfiguredByUser":
      case "wslBackendEnabled":
      case "wslOnly":
        if (typeof value !== "boolean") {
          errors.push(\`\${key}: expected boolean\`);
        }
        break;
      case "linuxPasswordStore":
        if (typeof value !== "string" || !LINUX_PASSWORD_STORES.has(value)) {
          errors.push(\`linuxPasswordStore: expected one of \${[...LINUX_PASSWORD_STORES].join(", ")}\`);
        }
        break;
      case "mainWindowBounds":
        if (value !== null) {
          if (!isPlainObject(value)) {
            errors.push("mainWindowBounds: expected null or object");
          } else {
            if (!Number.isInteger(value.x)) errors.push("mainWindowBounds.x: expected integer");
            if (!Number.isInteger(value.y)) errors.push("mainWindowBounds.y: expected integer");
            if (!Number.isInteger(value.width) || value.width < MIN_WIN_WIDTH) {
              errors.push(\`mainWindowBounds.width: expected integer >= \${MIN_WIN_WIDTH}\`);
            }
            if (!Number.isInteger(value.height) || value.height < MIN_WIN_HEIGHT) {
              errors.push(\`mainWindowBounds.height: expected integer >= \${MIN_WIN_HEIGHT}\`);
            }
          }
        }
        break;
      case "serverExposureMode":
        if (decodeExposureModeExit(value)._tag === "Failure") {
          errors.push("serverExposureMode: expected \\"local-only\\" | \\"network-accessible\\"");
        }
        break;
      case "tailscaleServePort":
        if (!Number.isInteger(value) || value < 1 || value > 65535) {
          errors.push("tailscaleServePort: expected integer between 1 and 65535");
        }
        break;
      case "updateChannel":
        if (decodeUpdateChannelExit(value)._tag === "Failure") {
          errors.push("updateChannel: expected \\"latest\\" | \\"nightly\\"");
        }
        break;
      case "wslDistro":
        if (value !== null && (typeof value !== "string" || !isValidDistroName(value))) {
          errors.push("wslDistro: expected null or valid WSL distro name");
        }
        break;
    }
  }
  return errors.length === 0 ? { ok: true } : { ok: false, errors };
}

function validateThemeCss(payload) {
  if (!isPlainObject(payload) || typeof payload.css !== "string") {
    return { ok: false, errors: ["Expected JSON object with string field css"] };
  }
  const errors = [];
  if (payload.css.length > THEME_CSS_MAX_LENGTH) {
    errors.push(\`css: length exceeds maximum of \${THEME_CSS_MAX_LENGTH} characters\`);
  }
  if (themeCssLoadsRemoteFiles(payload.css)) {
    errors.push("css: remote file loading is forbidden (@import, image-set(), and non-local url() are disallowed)");
  }
  return errors.length === 0 ? { ok: true } : { ok: false, errors };
}

function validateSidebarLayout(payload) {
  if (!isPlainObject(payload)) {
    return { ok: false, errors: ["Expected a JSON object for sidebarRowLayout"] };
  }
  for (const [line, values] of Object.entries(payload)) {
    if (!Array.isArray(values) || values.some((item) => typeof item !== "string")) {
      return { ok: false, errors: [\`\${line}: expected array of strings\`] };
    }
  }
  const problem = sidebarRowLayoutProblem(payload);
  return problem === null ? { ok: true } : { ok: false, errors: [problem] };
}

function validateKeybindings(payload, strict) {
  if (!Array.isArray(payload)) {
    return { ok: false, errors: ["Expected a JSON array of keybinding rules"] };
  }
  const errors = [];
  if (payload.length > MAX_KEYBINDINGS_COUNT) {
    errors.push(\`keybindings: exceeds maximum count of \${MAX_KEYBINDINGS_COUNT}\`);
  }
  for (let i = 0; i < payload.length; i += 1) {
    const entry = payload[i];
    if (!isPlainObject(entry)) {
      errors.push(\`[\${i}]: expected keybinding rule object\`);
      continue;
    }
    if (strict) {
      for (const key of Object.keys(entry)) {
        if (!KEYBINDING_RULE_KEYS.has(key)) {
          errors.push(\`[\${i}]: unknown keybinding field \${key}\`);
        }
      }
    }
    const decoded = decodeKeybindingRuleExit(entry);
    if (decoded._tag === "Failure") {
      for (const msg of safeErrorsFromExit(decoded)) {
        errors.push(\`[\${i}].\${msg}\`);
      }
      continue;
    }
    const compiled = compileResolvedKeybindingRule(decoded.value);
    if (compiled === null) {
      errors.push(\`[\${i}]: invalid keybinding shortcut or when expression\`);
    }
  }
  return errors.length === 0 ? { ok: true } : { ok: false, errors };
}

function dispatch(kind, payload, strict) {
  switch (kind) {
    case "client":
    case "validate-client":
      return validateClient(payload, strict);
    case "desktop":
    case "validate-desktop":
      return validateDesktop(payload, strict);
    case "theme-css":
    case "validate-theme-css":
      return validateThemeCss(payload);
    case "sidebar-layout":
    case "validate-sidebar-layout":
      return validateSidebarLayout(payload);
    case "keybindings":
    case "validate-keybindings":
      return validateKeybindings(payload, strict);
    default:
      return { ok: false, errors: [\`Unknown validation kind: \${String(kind)}\`] };
  }
}

function readJsonStdin() {
  const raw = fs.readFileSync(0, "utf8");
  try {
    return { ok: true, value: JSON.parse(raw) };
  } catch {
    return { ok: false, error: "Invalid JSON on stdin" };
  }
}

function main() {
  const args = process.argv.slice(2);
  const command = args[0];
  const strict = args.includes("--strict");

  if (command === "version") {
    process.stdout.write(JSON.stringify(META) + "\\n");
    process.exit(0);
  }

  if (command === "batch") {
    const parsed = readJsonStdin();
    if (!parsed.ok) {
      process.stdout.write(JSON.stringify({ ok: false, errors: [parsed.error] }) + "\\n");
      process.exit(1);
    }
    if (!Array.isArray(parsed.value)) {
      process.stdout.write(JSON.stringify({ ok: false, errors: ["Expected JSON array for batch"] }) + "\\n");
      process.exit(1);
    }
    const results = [];
    let allOk = true;
    for (const item of parsed.value) {
      if (!isPlainObject(item) || typeof item.kind !== "string") {
        allOk = false;
        results.push({ ok: false, errors: ["Expected { kind, payload, strict? } request object"] });
        continue;
      }
      const res = dispatch(item.kind, item.payload, item.strict === true || strict);
      if (!res.ok) allOk = false;
      results.push(res);
    }
    process.stdout.write(JSON.stringify({ ok: allOk, results }) + "\\n");
    process.exit(allOk ? 0 : 1);
  }

  if (
    command === "validate-client" ||
    command === "validate-desktop" ||
    command === "validate-theme-css" ||
    command === "validate-sidebar-layout" ||
    command === "validate-keybindings"
  ) {
    const parsed = readJsonStdin();
    if (!parsed.ok) {
      process.stdout.write(JSON.stringify({ ok: false, errors: [parsed.error] }) + "\\n");
      process.exit(1);
    }
    const result = dispatch(command, parsed.value, strict);
    process.stdout.write(JSON.stringify(result) + "\\n");
    process.exit(result.ok ? 0 : 1);
  }

  process.stdout.write(
    JSON.stringify({
      ok: false,
      errors: [
        "Usage: node upstream.codec.mjs <version|validate-client|validate-desktop|validate-theme-css|validate-sidebar-layout|validate-keybindings|batch> [--strict]",
      ],
    }) + "\\n",
  );
  process.exit(1);
}

main();
`;
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  const nodeModulesDir = resolveNodeModulesDir(options.depsDir);
  const esbuild = await import(pathToFileURL(path.join(nodeModulesDir, "esbuild", "lib", "main.js")).href);

  const upstream = JSON.parse(readText(options.upstreamJson));
  const runtimeVersion = upstream.version;
  const sourceRepo = upstream.repo;
  const sourceTag = upstream.tag;

  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "iced-t3-catalog-extractor-"));
  let sourceDir = options.sourceDir;
  try {
    if (!sourceDir) {
      sourceDir = path.join(tempRoot, "t3code");
      execFileSync(
        "git",
        [
          "clone",
          "--depth",
          "1",
          "--branch",
          sourceTag,
          `https://github.com/${sourceRepo}.git`,
          sourceDir,
        ],
        { stdio: "inherit" },
      );
    }

    sourceDir = fs.realpathSync(sourceDir);

    const sourceCommit = execFileSync("git", ["-C", sourceDir, "rev-parse", "HEAD"], {
      encoding: "utf8",
    }).trim();
    if (!/^[0-9a-f]{40}$/.test(sourceCommit)) {
      throw new Error(`Expected 40-char git commit SHA, got: ${sourceCommit}`);
    }

    const workspacePlugin = makeWorkspacePlugin(sourceDir);
    const metaBundlePath = path.join(tempRoot, "meta.mjs");
    await esbuild.build({
      stdin: {
        contents: `
          export { isOptional as isOptionalAst } from "effect/SchemaAST";
          export { ClientSettingsSchema, DEFAULT_CLIENT_SETTINGS, ServerSettings } from "@t3tools/contracts/settings";
          export { DesktopServerExposureModeSchema, DesktopUpdateChannelSchema } from "@t3tools/contracts/ipc";
          export {
            STATIC_KEYBINDING_COMMANDS,
            MAX_KEYBINDINGS_COUNT,
            MAX_SCRIPT_ID_LENGTH,
            MAX_WHEN_EXPRESSION_DEPTH,
          } from "@t3tools/contracts/keybindings";
          export { THEME_CSS_MAX_LENGTH } from "@t3tools/contracts/server";
          export {
            BUILT_IN_THEME_IDS,
            MOBILE_DEFAULT_THEME_ID,
            RESERVED_THEME_IDS,
            THEME_COLOR_ROLES,
            UNPUBLISHABLE_THEME_IDS,
          } from "@t3tools/shared/themePalettes";
          export { THEME_CSS_HOOKS } from "@t3tools/shared/themeCss";
          export {
            DEFAULT_STORED_SIDEBAR_ROW_LAYOUT,
            SIDEBAR_ROW_ITEM_FORMS,
            SIDEBAR_ROW_LINES,
          } from "@t3tools/shared/sidebarRowLayout";
          export { DEFAULT_LINUX_PASSWORD_STORE } from "${path.join(sourceDir, "apps", "desktop", "src", "linuxSecretStorage.ts")}";
        `,
        resolveDir: sourceDir,
        loader: "ts",
      },
      absWorkingDir: sourceDir,
      bundle: true,
      format: "esm",
      platform: "node",
      outfile: metaBundlePath,
      plugins: [workspacePlugin],
      nodePaths: [nodeModulesDir],
    });

    const mod = await import(pathToFileURL(metaBundlePath).href);

    const settingsSource = readText(
      path.join(sourceDir, "packages", "contracts", "src", "settings.ts"),
    );
    const keybindingsContractsSource = readText(
      path.join(sourceDir, "packages", "contracts", "src", "keybindings.ts"),
    );
    const sidebarSource = readText(
      path.join(sourceDir, "packages", "shared", "src", "sidebarRowLayout.ts"),
    );
    const envThemeSource = readText(
      path.join(sourceDir, "apps", "server", "src", "environmentTheme.ts"),
    );

    const contractMarkers = scanDirectoryForMarkers(
      path.join(sourceDir, "packages", "contracts", "src"),
      PR58867_MARKERS,
    );
    const serverMarkers = scanDirectoryForMarkers(
      path.join(sourceDir, "apps", "server", "src"),
      PR58867_MARKERS,
    );
    const allFoundMarkers = new Set([...contractMarkers, ...serverMarkers]);
    const serverClientSettingsSync = PR58867_MARKERS.every((marker) => allFoundMarkers.has(marker));

    const serverFieldNames = new Set(Object.keys(mod.ServerSettings.fields));
    const deprecatedClientKeys = extractDeprecatedClientKeys(settingsSource);
    const clientSettings = {};
    for (const key of Object.keys(mod.ClientSettingsSchema.fields).sort()) {
      const field = mod.ClientSettingsSchema.fields[key];
      const described = describeClientFieldSchema(field);
      const hasDefault =
        Object.hasOwn(mod.DEFAULT_CLIENT_SETTINGS, key) &&
        mod.DEFAULT_CLIENT_SETTINGS[key] !== undefined;
      if (!hasDefault && !mod.isOptionalAst(field.ast)) {
        throw new Error(`Client setting ${key} is not optional and has no default`);
      }
      const entry = {
        ...(hasDefault ? { default: mod.DEFAULT_CLIENT_SETTINGS[key] } : { hasDefault: false }),
        ...described,
        reach:
          serverClientSettingsSync && !DESKTOP_ONLY_UI_CLIENT_KEYS.has(key)
            ? "desktop+web"
            : "desktop-only",
      };
      if (serverFieldNames.has(key)) {
        entry.shadowedBy = `serverSettings.${key}`;
      }
      if (deprecatedClientKeys.has(key)) {
        entry.deprecated = true;
      }
      clientSettings[key] = entry;
    }

    const { desktopSettings, linuxPasswordStoreEnum, minWindowSize } = extractDesktopSettingsFacts(
      sourceDir,
      mod,
    );

    const maxKeyLength = extractIntegerConstant(
      keybindingsContractsSource,
      "MAX_KEYBINDING_VALUE_LENGTH",
    );
    const maxWhenLength = extractIntegerConstant(
      keybindingsContractsSource,
      "MAX_KEYBINDING_WHEN_LENGTH",
    );

    const sidebarItemIds = extractRegexStringList(
      sidebarSource,
      /const SIDEBAR_ROW_ITEM_IDS = \[([\s\S]*?)\]/,
      "SIDEBAR_ROW_ITEM_IDS",
    );
    const maxSpacers = extractIntegerConstant(sidebarSource, "MAX_SPACERS");

    const maxThemes = extractIntegerConstant(envThemeSource, "MAX_THEME_FILES");
    const maxTotalBytes = extractIntegerConstant(envThemeSource, "MAX_THEME_TOTAL_BYTES");
    const maxBackgroundBytes = extractIntegerConstant(envThemeSource, "MAX_THEME_BACKGROUND_BYTES");
    const backgroundExtensions = extractRegexStringList(
      envThemeSource,
      /const THEME_BACKGROUND_EXTENSIONS = \[([\s\S]*?)\]/,
      "THEME_BACKGROUND_EXTENSIONS",
    );
    const maxCssLength = mod.THEME_CSS_MAX_LENGTH;
    const maxFileBytes = 6 * maxCssLength + 16 * 1024;

    const providers = extractProviderDriverFacts(settingsSource);

    const facts = sortKeysDeep({
      capabilities: {
        pr58867Markers: PR58867_MARKERS,
        serverClientSettingsSync,
      },
      clientSettings,
      desktopSettings,
      keybindings: {
        commands: [...mod.STATIC_KEYBINDING_COMMANDS].sort(),
        dynamicCommandPattern: "script.<id>.run",
        grammar: {
          keyAliases: {
            esc: "escape",
            space: " ",
          },
          modifierAliases: {
            cmd: "meta",
            control: "ctrl",
            option: "alt",
          },
          modifiers: ["alt", "ctrl", "meta", "mod", "shift"],
          separator: "+",
          singleChordOnly: true,
          whenOperators: ["!", "&&", "||", "(", ")"],
        },
        maxCount: mod.MAX_KEYBINDINGS_COUNT,
        maxKeyLength,
        maxScriptIdLength: mod.MAX_SCRIPT_ID_LENGTH,
        maxWhenDepth: mod.MAX_WHEN_EXPRESSION_DEPTH,
        maxWhenLength,
        scriptIdPattern: "^[a-z0-9][a-z0-9-]*$",
      },
      providers,
      runtimeVersion,
      schemaVersion: 1,
      sidebarRowLayout: {
        cannotHide: ["spacer", "title"],
        defaultLayout: mod.DEFAULT_STORED_SIDEBAR_ROW_LAYOUT,
        emptyMeansDefault: true,
        itemForms: mod.SIDEBAR_ROW_ITEM_FORMS,
        itemIds: sidebarItemIds,
        keepAllowedValues: [[], ["middle", "bottom"]],
        lines: [...mod.SIDEBAR_ROW_LINES],
        maxSpacers,
        repeatableItems: ["spacer"],
        specialKeys: ["keep"],
      },
      sourceCommit,
      sourceRepo,
      sourceTag,
      themes: {
        backgroundExtensions,
        builtInIds: [...mod.BUILT_IN_THEME_IDS].sort(),
        colorRoles: [...mod.THEME_COLOR_ROLES].sort(),
        cssHooks: mod.THEME_CSS_HOOKS.map((hook) => ({
          selector: hook.selector,
          styles: hook.styles,
        })),
        maxBackgroundBytes,
        maxCssLength,
        maxFileBytes,
        maxThemes,
        maxTotalBytes,
        reservedIds: [...mod.UNPUBLISHABLE_THEME_IDS].sort(),
      },
    });

    fs.mkdirSync(path.dirname(options.factsOut), { recursive: true });
    fs.writeFileSync(options.factsOut, `${JSON.stringify(facts, null, 2)}\n`, "utf8");

    const codecMetadata = {
      runtimeVersion,
      sourceCommit,
      schemaVersion: 1,
    };
    const codecEntrySource = buildCodecSource(codecMetadata, {
      desktopKeys: Object.keys(desktopSettings).sort(),
      linuxPasswordStoreEnum,
      minWindowSize,
      wslPathParsingImport: "./apps/desktop/src/wsl/wslPathParsing.ts",
    });

    fs.mkdirSync(path.dirname(options.codecOut), { recursive: true });
    await esbuild.build({
      stdin: {
        contents: codecEntrySource,
        resolveDir: sourceDir,
        loader: "ts",
      },
      absWorkingDir: sourceDir,
      bundle: true,
      charset: "utf8",
      format: "esm",
      keepNames: false,
      legalComments: "none",
      minify: true,
      nodePaths: [nodeModulesDir],
      outfile: options.codecOut,
      platform: "node",
      plugins: [workspacePlugin],
      sourcemap: false,
      target: "node20",
      treeShaking: true,
    });
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
}

await main();
