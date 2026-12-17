{
  runtimeLib,
  schemaPath ? ../manifest/schema.json,
  oracleScript ? ../scripts/t3_oracle.py,
}:
let
  # Inspect the logical setting path, not just the operation's root. This must
  # run before toJSON or writeText: a rejected manifest must not enter the store.
  isSecretProviderRef =
    v:
    builtins.isAttrs v
    &&
      builtins.attrNames v == [
        "provider"
        "reference"
      ]
    && builtins.isString v.provider
    && v.provider != ""
    && builtins.isString v.reference
    && v.reference != "";

  checkValue =
    path: value:
    let
      # Match ASCII and Unicode whitespace sequences (UTF-8 alternation, not
      # byte bracket classes) matching Python's str.strip(), plus U+FEFF BOM
      # as an intentional stricter guard.
      ws =
        "("
        + builtins.concatStringsSep "|" (
          [ "[[:space:]]" ]
          ++ builtins.fromJSON ''
            [
              "\u001c", "\u001d", "\u001e", "\u001f",
              "\u0085", "\u00a0", "\u1680",
              "\u2000", "\u2001", "\u2002", "\u2003", "\u2004", "\u2005",
              "\u2006", "\u2007", "\u2008", "\u2009", "\u200a",
              "\u2028", "\u2029", "\u202f", "\u205f", "\u3000", "\ufeff"
            ]
          ''
        )
        + ")*";
      authHeaderRegex = "${ws}([Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn]|[Pp][Rr][Oo][Xx][Yy]-[Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn])${ws}";
      secret = builtins.any (pattern: builtins.match pattern path != null) [
        "cloudSpeechCredentials[.].+"
        "providerInstances[.].+[.]config[.](serverPassword|apiKey|accessToken|apiToken|token)"
        "mcpServers[.].+[.]transport[.]oauth[.]clientSecret([.]value)?"
        "mcpServers[.].+[.]headers[.]${authHeaderRegex}"
        "textGenerators[.].+[.]apiKey"
        "usageLimitSources[.].+[.]managementKey"
        "easDeviceHosts[.].+[.](accessToken|token|apiToken)"
        "simlockDeviceHosts[.].+[.]agentToken"
        "sourceControlHosts[.].+[.](token|accessToken|apiToken|personalAccessToken|appPassword|password)"
        "sourceControlHosts[.].+[.](tokens|signIns)[.].+"
      ];
      hasUrlUserinfo =
        v: builtins.isString v && builtins.match "${ws}[Hh][Tt][Tt][Pp][Ss]?://[^/?#@]+@.*" v != null;
      isAuthHeader =
        builtins.isAttrs value
        && builtins.match "mcpServers[.].+[.]headers[.][^.]+" path != null
        && builtins.isString (value.name or null)
        && builtins.match authHeaderRegex value.name != null;
      populatedPlaintext = v: v != null && v != "" && v != [ ] && v != { } && !(isSecretProviderRef v);
      reject = field: throw "iced-t3: plaintext secret forbidden at ${field}";
    in
    if isSecretProviderRef value then
      true
    else if hasUrlUserinfo value then
      reject path
    else if secret && builtins.isString value && value != "" then
      reject path
    else if
      secret && !(builtins.isAttrs value) && !(builtins.isList value) && populatedPlaintext value
    then
      reject path
    else if isAuthHeader && populatedPlaintext (value.value or null) then
      reject "${path}.value"
    else if
      builtins.isAttrs value
      && (value.sensitive or false) == true
      && populatedPlaintext (value.value or null)
    then
      reject "${path}.value"
    else if builtins.isAttrs value && !(value ? outPath && (value.type or null) == "derivation") then
      builtins.all (key: checkValue "${path}.${key}" value.${key}) (builtins.attrNames value)
    else if builtins.isList value then
      builtins.all (i: checkValue "${path}.${toString i}" (builtins.elemAt value i)) (
        builtins.genList (i: i) (builtins.length value)
      )
    else
      true;

  checkUnit =
    unit:
    let
      check = checkValue (builtins.concatStringsSep "." unit.path);
    in
    check unit.value
    && builtins.all (form: form == { __iced_t3_absent__ = true; } || check form) (
      unit.expectedPersistedForms or [ ]
    );

  assertNoManifestSecrets =
    manifest:
    builtins.all (op: checkUnit op && builtins.all checkUnit (op.leafUnits or [ ])) (
      manifest.operations or [ ]
    )
    && builtins.all (key: checkValue key (manifest.defaults.${key}.value or null)) (
      builtins.attrNames (manifest.defaults or { })
    )
    && builtins.all (
      migration:
      !(migration.params ? onlyIfValueEquals)
      || checkValue (builtins.concatStringsSep "." migration.params.path) migration.params.onlyIfValueEquals
    ) (manifest.migrations or [ ]);

  # The oracle atomically replaces a sibling temporary file. Stage it in the
  # build directory: a sandbox may permit only $out itself in the store.
  introspectRuntime =
    { pkgs, runtime }:
    pkgs.runCommand "iced-t3-introspection.json"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        t3Binary = runtimeLib.resolveT3Binary runtime;
      }
      ''
        python3 ${oracleScript} introspect --t3-bin "$t3Binary" --output introspection.json
        mv introspection.json "$out"
      '';

  runManifest =
    command:
    {
      pkgs,
      runtime,
      manifest,
      introspection ? null,
      requiredFeatures ? [ ],
      checkThemeFiles ? true,
    }:
    let
      inherit (pkgs) lib;
      fromAttrs = builtins.isAttrs manifest && !lib.isDerivation manifest;
      fromPath = builtins.isPath manifest;
      compile = command == "compile";
    in
    # Check both Nix attrsets and local JSON file paths before anything can be
    # copied into the Nix store. Already-store-backed derivations/strings must
    # be secret-free before they are passed here (and Python still rejects them).
    assert !fromAttrs || assertNoManifestSecrets manifest;
    assert !fromPath || assertNoManifestSecrets (builtins.fromJSON (builtins.readFile manifest));
    pkgs.runCommand "iced-t3-${if compile then "manifest" else "validation"}.json"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        # A file in buildInputs is sourced as a shell hook. Bind the report
        # directly so Nix builds the check without trying to execute its JSON.
        featureReport =
          if requiredFeatures == [ ] then
            null
          else
            runtimeLib.checkRuntimeFeatures { inherit pkgs runtime requiredFeatures; };
        t3Binary = runtimeLib.resolveT3Binary runtime;
        manifestFile =
          if fromAttrs then pkgs.writeText "iced-t3-raw.json" (builtins.toJSON manifest) else manifest;
        introspectionFile =
          if introspection == null then introspectRuntime { inherit pkgs runtime; } else introspection;
      }
      ''
        python3 ${oracleScript} ${command} \
          --t3-bin "$t3Binary" --manifest "$manifestFile" \
          --schema ${schemaPath} --introspection "$introspectionFile" \
          ${lib.optionalString checkThemeFiles "--check-theme-files"} ${lib.optionalString compile "--output manifest.json"}
        ${if compile then ''mv manifest.json "$out"'' else ''echo '{"valid":true}' > "$out"''}
      '';
in
{
  inherit introspectRuntime assertNoManifestSecrets;
  validateManifest = runManifest "validate";
  compileManifest = runManifest "compile";
}
