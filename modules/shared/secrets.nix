{ lib, ... }:
let
  inherit (builtins)
    all
    any
    attrNames
    elem
    elemAt
    isAttrs
    isList
    isPath
    isString
    length
    match
    split
    ;

  rules = builtins.fromJSON (builtins.readFile ../../data/secret-rules.json);
  fail = msg: throw "iced-t3: ${msg}";
  reject =
    path:
    fail "plaintext secret forbidden at ${lib.showAttrPath path}; use a supported secret reference or supply it at runtime";
  populated = v: v != null && v != "" && v != [ ] && v != { };
  isSecretProviderRef =
    v:
    isAttrs v
    && attrNames v == rules.secretProviderRefKeys
    && all (key: isString v.${key} && lib.trim v.${key} != "") rules.secretProviderRefKeys;

  normalize =
    name: lib.concatStrings (builtins.filter isString (split "[^a-z0-9]+" (lib.toLower name)));
  endsWith = suffixes: name: any (suffix: lib.hasSuffix suffix name) suffixes;
  genericKeys = map normalize rules.genericCredentialKeys;
  credentialName = name: elem name genericKeys || endsWith rules.credentialKeySuffixes name;
  headerNames = map normalize rules.secretHeaderNames;
  envNames = map normalize rules.secretEnvNames;
  envSuffixes = map normalize rules.secretEnvSuffixes;
  safeEnvNames = map normalize rules.nonSecretEnvNames;
  safeEnvSuffixes = map normalize rules.nonSecretEnvSuffixes;

  isSecretEnvName =
    name:
    let
      key = normalize name;
    in
    !(elem key safeEnvNames || endsWith safeEnvSuffixes key)
    && (elem key envNames || endsWith envSuffixes key || credentialName key);

  isSecretHeaderName =
    name:
    let
      key = normalize name;
    in
    elem key headerNames || credentialName key;

  ascii = lib.stringToCharacters "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_. ";
  encoded = map (c: "%${lib.toLower (lib.toHexString (lib.strings.charToInt c))}") ascii;
  decodeName = name: builtins.replaceStrings encoded ascii (lib.toLower name);
  queryNames = map normalize rules.secretQueryNames;
  secretQuery =
    name:
    let
      key = normalize (decodeName name);
    in
    elem key queryNames || endsWith rules.secretQuerySuffixes key || isSecretEnvName key;

  captures = pattern: text: builtins.filter isList (split pattern text);
  hasMatch = pattern: text: captures pattern text != [ ];
  headerPattern =
    "(^|[^a-z0-9_-])("
    + lib.concatStringsSep "|" rules.secretHeaderNames
    + ")[[:space:]]*:[[:space:]]*[^[:space:]]";
  flagNames = map normalize rules.secretFlagWords;
  secretFlag =
    name:
    let
      parts = builtins.filter isString (split "[-_]+" name);
    in
    any (i: elem (lib.concatStrings (lib.drop i parts)) flagNames) (lib.range 0 (length parts - 1));

  hasSecretArgs =
    args:
    let
      unquoted = builtins.replaceStrings [ "'" "\"" ] [ "" "" ] (lib.toLower args);
      tokens = builtins.filter (s: isString s && s != "") (split "[[:space:]]+" unquoted);
      inspect =
        i: token:
        let
          flag = match "--?([a-z0-9_-]+)(=(.*))?" token;
          next = if i + 1 < length tokens then elemAt tokens (i + 1) else "";
        in
        flag != null
        && secretFlag (elemAt flag 0)
        && (if elemAt flag 1 != null then elemAt flag 2 != "" else next != "" && !lib.hasPrefix "-" next);
    in
    any lib.id (lib.imap0 inspect tokens);

  hasSecretString =
    text:
    let
      lower = lib.toLower text;
    in
    (
      lib.hasInfix "://" text
      && (
        hasMatch "://[^/?#@[:space:]]*:[^/?#@[:space:]]*@" text
        || hasMatch "https?://[^/?#@[:space:]]+@" lower
      )
    )
    || (
      lib.hasInfix "=" text
      && (
        any (m: secretQuery (builtins.head m)) (
          captures "[?#&;]([^=?#&;[:space:]]+)=[^&#;[:space:]'\"<>)]" text
        )
        || any (m: isSecretEnvName (elemAt m 1)) (
          captures "(^|[[:space:]'\"])([A-Za-z_][A-Za-z0-9_]*)=['\"]?[^[:space:]'\"]" text
        )
      )
    )
    || (lib.hasInfix ":" text && hasMatch headerPattern lower)
    || (
      lib.hasInfix "bearer" lower && hasMatch "(^|[^a-z0-9_])bearer[[:space:]]+[-a-z0-9._~+/=]+" lower
    )
    || (lib.hasInfix "-" text && hasSecretArgs text);

  pathMatches =
    path: pattern:
    let
      offset = length path - length pattern;
    in
    offset >= 0
    && all lib.id (lib.imap0 (i: part: part == "*" || elemAt path (offset + i) == part) pattern);

  last = path: if path == [ ] then "" else lib.last path;
  parent = path: if path == [ ] then [ ] else lib.init path;
  entryKind =
    path:
    let
      key = last path;
    in
    if elem key rules.envKeys then
      "env"
    else if elem key rules.headerKeys then
      "header"
    else
      null;

  scopedContainer =
    path:
    any (
      rule:
      last path == rule.containerKey
      && length path >= rule.minDepth
      && elem rule.root (lib.take (length path - rule.minDepth + 1) path)
    ) rules.sensitiveContainerRules;

  walk =
    path: value:
    let
      key = last path;
      prefix = parent path;
      container = entryKind prefix;
      entryName = if isAttrs value && isString (value.name or null) then value.name else null;
      secretName = if container == "header" then isSecretHeaderName else isSecretEnvName;
      sensitiveEntry =
        isAttrs value
        && (
          (value.sensitive or false) == true
          || (container != null && entryName != null && secretName entryName)
        );
      sensitivePath = any (pathMatches path) rules.sensitivePathPatterns;
      scopedKey = any (
        root: elem root (parent prefix) && elem key rules.rootScopedKeys.${root}.credentials
      ) (attrNames rules.rootScopedKeys);
      refAllowed =
        sensitivePath || scopedContainer prefix || (key == "value" && scopedContainer (parent prefix));
      sensitive =
        sensitivePath
        || scopedKey
        || (
          if container != null then
            secretName key
          else if elem key rules.credentialRootKeys then
            !isAttrs value
          else
            credentialName (normalize key)
        );
      args = elem key rules.argKeys || key == "extraArgs";
    in
    if isSecretProviderRef value then
      if refAllowed && all (s: !hasSecretString s) (builtins.attrValues value) then true else reject path
    else if sensitive && populated value then
      reject path
    else if sensitiveEntry && populated (value.value or null) && !isSecretProviderRef value.value then
      reject (path ++ [ "value" ])
    else if isString value && hasSecretString value then
      reject path
    else if
      args && isList value && hasSecretString (lib.concatStringsSep " " (builtins.filter isString value))
    then
      reject path
    else if isAttrs value && !(value ? outPath && lib.isDerivation value) then
      all (k: walk (path ++ [ k ]) value.${k}) (attrNames value)
    else if isList value then
      all lib.id (lib.imap0 (i: item: walk (path ++ [ (toString i) ]) item) value)
    else
      true;

  checkAt = path: value: walk [ ] (lib.setAttrByPath path value);

  checkUnit =
    unit:
    let
      check = checkAt (unit.path or [ ]);
      checkForm = form: form == { __iced_t3_absent__ = true; } || check form;
    in
    check (unit.value or null)
    && all checkForm ((unit.expectedPersistedForms or [ ]) ++ (unit.unsetForms or [ ]))
    && all checkUnit (unit.leafUnits or [ ]);

  readableSource =
    path:
    isPath path
    || (
      isString path
      && lib.hasPrefix "/" path
      && !any (ctx: ctx ? outputs) (builtins.attrValues (builtins.getContext path))
    );

  checkTheme =
    id: theme:
    walk [ "themes" id ] theme
    && (
      !readableSource (theme.sourcePath or null)
      || walk [ "themes" id ] (builtins.fromJSON (builtins.readFile theme.sourcePath))
    );

  assertNoManifestSecrets =
    source:
    let
      manifest = if readableSource source then builtins.fromJSON (builtins.readFile source) else source;
    in
    all checkUnit (manifest.operations or [ ])
    && all lib.id (
      lib.mapAttrsToList (key: entry: checkAt (lib.splitString "." key) (entry.value or null)) (
        manifest.defaults or { }
      )
    )
    && all (
      migration:
      let
        params = migration.params or { };
      in
      !(params ? onlyIfValueEquals) || checkAt (params.path or [ ]) params.onlyIfValueEquals
    ) (manifest.migrations or [ ])
    && all lib.id (lib.mapAttrsToList checkTheme (manifest.themes or { }));

  assertNoPolicySecrets =
    document:
    walk [ "policy" ] (removeAttrs document [ "settings" ])
    && all lib.id (
      lib.mapAttrsToList (key: entry: checkAt (lib.splitString "." key) entry.value) (
        document.settings or { }
      )
    );

  assertNoServiceSecrets =
    where: server:
    if any (name: lib.toUpper name == "T3CODE_AUTH_TOKEN") (attrNames server.environment) then
      fail "${where}.environment: T3CODE_AUTH_TOKEN must not be set in a Nix service definition"
    else
      walk [ "server" ] { inherit (server) environment extraArgs; }
      && assertSafeEnvironmentFile "${where}.environmentFile" server.environmentFile;

  assertSafeEnvironmentFile =
    where: pathOrNull:
    let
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
in
{
  inherit
    assertNoManifestSecrets
    assertNoServiceSecrets
    assertNoPolicySecrets
    isSecretEnvName
    isSecretHeaderName
    isSecretProviderRef
    ;
  assertNoSecretsAt = walk;
  secretRules = rules;
}
