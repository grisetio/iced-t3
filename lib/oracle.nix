{
  lib,
  runtimeLib,
  packages ? { },
  schemaPath ? ../manifest/schema.json,
}:
let
  inherit (import ../modules/shared/secrets.nix { inherit lib; }) assertNoManifestSecrets;
  oracle =
    pkgs: oraclePackage:
    let
      package =
        if oraclePackage != null then
          oraclePackage
        else
          packages.${pkgs.stdenv.hostPlatform.system}.t3-oracle;
    in
    "${package}/bin/t3-oracle";

  inputs = "--codec ${../releases/upstream.codec.mjs} --facts ${../releases/upstream.facts.json} --secret-rules ${../data/secret-rules.json}";

  introspectRuntime =
    {
      pkgs,
      runtime,
      oraclePackage ? null,
    }:
    pkgs.runCommand "iced-t3-introspection.json"
      {
        OPENSSL_CONF = "/dev/null";
        t3Binary = runtimeLib.resolveT3Binary runtime;
      }
      ''
        ${oracle pkgs oraclePackage} introspect --t3-bin "$t3Binary" ${inputs} --output introspection.json
        mv introspection.json "$out"
      '';

  runManifest =
    command:
    {
      pkgs,
      runtime,
      manifest,
      introspection ? null,
      oraclePackage ? null,
      requiredFeatures ? [ ],
      checkThemeFiles ? true,
      allowUnknownClientKeys ? false,
    }:
    let
      fromAttrs = builtins.isAttrs manifest && !lib.isDerivation manifest;
      compile = command == "compile";
    in
    assert assertNoManifestSecrets manifest;
    pkgs.runCommand "iced-t3-${if compile then "manifest" else "validation"}.json"
      {
        OPENSSL_CONF = "/dev/null";
        featureReport =
          if requiredFeatures == [ ] then
            null
          else
            runtimeLib.checkRuntimeFeatures { inherit pkgs runtime requiredFeatures; };
        t3Binary = runtimeLib.resolveT3Binary runtime;
        manifestFile =
          if fromAttrs then pkgs.writeText "iced-t3-raw.json" (builtins.toJSON manifest) else manifest;
        introspectionFile =
          if introspection == null then
            introspectRuntime { inherit pkgs runtime oraclePackage; }
          else
            introspection;
      }
      ''
        ${oracle pkgs oraclePackage} ${command} \
          --t3-bin "$t3Binary" --manifest "$manifestFile" \
          --schema ${schemaPath} --introspection "$introspectionFile" ${inputs} \
          ${lib.optionalString allowUnknownClientKeys "--allow-unknown-client-keys"} \
          ${lib.optionalString checkThemeFiles "--check-theme-files"} ${lib.optionalString compile "--output manifest.json"}
        ${if compile then ''mv manifest.json "$out"'' else ''echo '{"valid":true}' > "$out"''}
      '';
in
{
  inherit introspectRuntime assertNoManifestSecrets;
  validateManifest = runManifest "validate";
  compileManifest = runManifest "compile";
}
