# Evaluation-time secret guards for the Nix modules.
#
# Every check here runs before `builtins.toJSON`, `pkgs.writeText`, or a
# service definition can copy a value into the Nix store. Error messages name
# the location and key only; they never include the rejected value.
{ lib, oracleLib }:
let
  inherit (builtins)
    all
    attrNames
    elemAt
    genList
    isAttrs
    isList
    isPath
    isString
    length
    match
    ;

  isSecretProviderRef =
    v:
    isAttrs v
    &&
      attrNames v == [
        "provider"
        "reference"
      ]
    && isString v.provider
    && v.provider != ""
    && isString v.reference
    && v.reference != "";

  # Values that carry no secret: unset, empty, or a reference T3 resolves at
  # runtime from its secret store.
  isEmptyOrRef = v: v == null || v == "" || v == [ ] || v == { } || isSecretProviderRef v;

  # Environment variable names that are known not to hold secrets even though
  # they end in a secret-looking suffix.
  nonSecretEnvNames = [
    "T3_CLAUDE_LATCH_CAP"
    "LATCH_AGENT_SOCKET"
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS"
  ];
  nonSecretEnvPatterns = [
    ".*_PUBLISHABLE_KEY"
    ".*_CLIENT_ID"
    ".*_TOKENS"
    ".*_TOKEN_LIMIT"
  ];
  secretEnvNames = [
    "T3CODE_AUTH_TOKEN"
    "GITHUB_TOKEN"
    "GH_TOKEN"
    "OPENAI_API_KEY"
    "ANTHROPIC_API_KEY"
  ];
  # A bare `TOKEN` or `API_KEY` also matches (the prefix is optional).
  secretEnvPattern = "(.*_)?(API_KEY|APIKEY|SECRET|SECRET_KEY|PASSWORD|PASSWD|ACCESS_TOKEN|AUTH_TOKEN|REFRESH_TOKEN|PRIVATE_KEY|BEARER_TOKEN|TOKEN)";

  isSecretEnvName =
    name:
    let
      upper = lib.toUpper (lib.trim name);
    in
    !(builtins.elem upper nonSecretEnvNames)
    && !(builtins.any (p: match p upper != null) nonSecretEnvPatterns)
    && (builtins.elem upper secretEnvNames || match secretEnvPattern upper != null);

  # Header names that carry credentials (compared trimmed and lowercased).
  secretHeaderNames = [
    "authorization"
    "proxy-authorization"
    "x-api-key"
    "api-key"
    "x-auth-token"
    "x-access-token"
    "cookie"
  ];
  isSecretHeaderName = name: builtins.elem (lib.toLower (lib.trim name)) secretHeaderNames;

  # `scheme://user:password@` for any scheme, or any userinfo on http(s),
  # anywhere in the string (oracle rejects http(s) userinfo too).
  hasUrlCredentials =
    v:
    isString v
    && (
      match "(.*[^A-Za-z0-9+.-])?[A-Za-z][A-Za-z0-9+.-]*://[^/?#@[:space:]]*:[^/?#@[:space:]]*@.*" v
      != null
      || match "(.*[^A-Za-z0-9+.-])?[Hh][Tt][Tt][Pp][Ss]?://[^/?#@[:space:]]+@.*" v != null
    );

  fail = msg: throw "iced-t3: ${msg}";

  assertNoServiceEnvSecrets =
    where: envAttrs:
    let
      check =
        name:
        let
          value = envAttrs.${name};
          upper = lib.toUpper name;
        in
        if upper == "T3CODE_AUTH_TOKEN" && value != null then
          fail "${where}: environment variable '${name}' must not be set in a Nix service definition; the T3 server generates its own auth token"
        else if value != null && value != "" && isSecretEnvName name then
          fail "${where}: environment variable '${name}' looks like a secret; deliver it through an environmentFile (a runtime path outside the Nix store) instead of a plaintext value"
        else if hasUrlCredentials (if isString value then value else "") then
          fail "${where}: environment variable '${name}' contains URL credentials (user:password@); deliver it through an environmentFile instead"
        else
          true;
    in
    if envAttrs == null then true else all check (attrNames envAttrs);

  assertSafeEnvironmentFile =
    where: pathOrNull:
    let
      # systemd accepts a leading "-" to mark the file optional.
      stripped = if isString pathOrNull then lib.removePrefix "-" pathOrNull else "";
    in
    if pathOrNull == null then
      true
    else if isPath pathOrNull then
      fail "${where}: environmentFile must be a runtime path string (for example \"/run/secrets/t3.env\"), not a Nix path literal; a path literal would copy the secret into the Nix store"
    else if lib.isDerivation pathOrNull || (isAttrs pathOrNull && pathOrNull ? outPath) then
      fail "${where}: environmentFile must be a runtime path string outside the Nix store, not a package"
    else if !(isString pathOrNull) then
      fail "${where}: environmentFile must be a string path"
    else if lib.hasPrefix builtins.storeDir stripped then
      fail "${where}: environmentFile points into ${builtins.storeDir}; secrets in the Nix store are world-readable. Use a runtime path such as /run/secrets/..."
    else if !(lib.hasPrefix "/" stripped) then
      fail "${where}: environmentFile must be an absolute path"
    else
      true;

  # A single environment or header entry: list element `{ name; value; ... }`
  # or an attrset entry `name = value`.
  checkEntry =
    kind: where: name: value:
    let
      secretName = if kind == "header" then isSecretHeaderName name else isSecretEnvName name;
      label = if kind == "header" then "header" else "environment variable";
    in
    if !(isString name) || isEmptyOrRef value then
      true
    else if secretName then
      fail "plaintext secret forbidden at ${where} (${label} '${lib.trim name}'); leave the value empty and supply it at runtime, or use a { provider; reference; } secret reference"
    else
      true;

  # Classify the container holding env/header entries by its logical path.
  containerKind =
    segs:
    let
      n = length segs;
      parent = if n >= 1 then elemAt segs (n - 1) else null;
      root = if n >= 1 then elemAt segs 0 else null;
    in
    if root == "mcpServers" && n >= 3 && parent == "headers" then
      "header"
    else if root == "mcpServers" && n >= 3 && parent == "env" then
      "env"
    else if root == "providerInstances" && n >= 3 && parent == "environment" then
      "env"
    else if root == "textGenerators" && n >= 3 && (parent == "environment" || parent == "env") then
      "env"
    else
      null;

  # Walk every node, so the check covers whole records, partial operations
  # (for example `mcpServers.gh.transport.env`), and single entries alike.
  walk =
    segs: value:
    let
      path = lib.concatStringsSep "." segs;
      n = length segs;
      # `segs` ends at an entry inside a container: `[..., "env", "<k>"]`.
      entryKind = if n >= 1 then containerKind (lib.sublist 0 (n - 1) segs) else null;
      urlCredsOk =
        if isString value && hasUrlCredentials value then
          fail "plaintext secret forbidden at ${path} (URL credentials); supply credentials at runtime instead"
        else
          true;
      entryOk =
        if entryKind == null then
          true
        else if isAttrs value && value ? name && !(isSecretProviderRef value) then
          checkEntry entryKind "${path}.value" value.name (value.value or null)
        else if isAttrs value || isList value then
          true
        else
          checkEntry entryKind path (elemAt segs (n - 1)) value;
    in
    urlCredsOk
    && entryOk
    && (
      if isAttrs value && !(lib.isDerivation value) && !(isSecretProviderRef value) then
        all (k: walk (segs ++ [ k ]) value.${k}) (attrNames value)
      else if isList value then
        all (i: walk (segs ++ [ (toString i) ]) (elemAt value i)) (genList (i: i) (length value))
      else
        true
    );

  checkOperation =
    op:
    walk (op.path or [ ]) (op.value or null)
    && all (unit: walk (unit.path or [ ]) (unit.value or null)) (op.leafUnits or [ ]);

  checkMigration =
    migration:
    let
      params = migration.params or { };
    in
    !(params ? onlyIfValueEquals) || walk (params.path or [ ]) params.onlyIfValueEquals;

  assertNoManifestExtraSecrets =
    manifest:
    oracleLib.assertNoManifestSecrets manifest
    && all checkOperation (manifest.operations or [ ])
    && all checkMigration (manifest.migrations or [ ]);

  # Policy settings are keyed by dotted T3 setting names. Each entry is
  # `{ locked; value; }` or a raw value.
  assertNoPolicySecrets =
    where: settingsAttrs:
    let
      unwrap =
        v:
        if isAttrs v && v ? value && all (k: k == "locked" || k == "value") (attrNames v) then
          v.value
        else
          v;
      operations = map (key: {
        id = "${where}.${key}";
        path = lib.splitString "." key;
        value = unwrap settingsAttrs.${key};
      }) (attrNames settingsAttrs);
    in
    # Failures name the logical setting path (the dotted policy key plus the
    # nested location), never the value.
    assertNoManifestExtraSecrets { inherit operations; };
in
{
  inherit
    assertNoServiceEnvSecrets
    assertSafeEnvironmentFile
    assertNoPolicySecrets
    assertNoManifestExtraSecrets
    isSecretEnvName
    isSecretHeaderName
    isSecretProviderRef
    ;
}
