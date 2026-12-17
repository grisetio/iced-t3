# Native T3 Code managed policy: option declarations and a build-time
# validated policy file.
#
# The policy file is checked twice at build time against the selected runtime:
#   1. every setting root must appear in `t3 policy settings` (via the
#      introspection cache), because `t3 policy check` silently accepts retired
#      keys such as `linkedEnvironmentsEnabled`;
#   2. `t3 policy check` must accept the document.
{ runtimeLib, oracleLib }:
let
  # A raw JSON value or `{ locked ? true; value; }` -> `{ locked; value; }`.
  normalizeSetting =
    key: v:
    if
      builtins.isAttrs v
      && v ? value
      && builtins.all (k: k == "locked" || k == "value") (builtins.attrNames v)
    then
      if builtins.isBool (v.locked or true) then
        {
          locked = v.locked or true;
          inherit (v) value;
        }
      else
        throw "iced-t3: policy.settings.\"${key}\".locked must be a boolean"
    else
      {
        locked = true;
        value = v;
      };

  rootCheckScript = ''
    import json
    import sys

    with open(sys.argv[1], encoding="utf-8") as handle:
        introspection = json.load(handle)
    with open(sys.argv[2], encoding="utf-8") as handle:
        policy = json.load(handle)

    known = {name.split(".", 1)[0] for name in introspection["defaults"]}
    unknown = sorted(
        key for key in policy.get("settings", {}) if key.split(".", 1)[0] not in known
    )
    if unknown:
        sys.stderr.write(
            "iced-t3: managed policy names setting(s) that T3 %s does not manage "
            "(retired or misspelled; t3 policy check ignores them silently):\n"
            % introspection["runtimeVersion"]
        )
        for key in unknown:
            sys.stderr.write("  - %s\n" % key)
        sys.exit(1)
  '';

  buildPolicyFile =
    {
      pkgs,
      lib,
      runtime,
      introspection ? null,
      organization ? "iced-t3",
      supportUrl ? null,
      settings ? { },
      limits ? { },
    }:
    let
      secrets = import ./secrets.nix { inherit lib oracleLib; };
      normalizedSettings = lib.mapAttrs normalizeSetting settings;
      badKeys = builtins.filter (key: builtins.any (segment: segment == "") (lib.splitString "." key)) (
        builtins.attrNames normalizedSettings
      );
      document = {
        schemaVersion = 1;
        inherit organization;
      }
      // lib.optionalAttrs (supportUrl != null) { inherit supportUrl; }
      // lib.optionalAttrs (normalizedSettings != { }) { settings = normalizedSettings; }
      // lib.optionalAttrs (limits != { }) { inherit limits; };
    in
    assert lib.assertMsg (organization != "") "iced-t3: policy.organization must be non-empty";
    assert lib.assertMsg (badKeys == [ ])
      "iced-t3: policy.settings has empty setting path segment(s) in: ${lib.concatStringsSep ", " badKeys}";
    # Must run before writeText: a rejected secret never enters the store.
    assert secrets.assertNoPolicySecrets "policy.settings" normalizedSettings;
    pkgs.runCommand "iced-t3-policy.json"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        preferLocalBuild = true;
        # Bound as plain attributes (not buildInputs) and read in the build
        # script, so Nix always builds both checks first.
        featureReport = runtimeLib.checkRuntimeFeatures {
          inherit pkgs runtime;
          requiredFeatures = [ "managedPolicy" ];
        };
        introspectionFile =
          if introspection == null then
            oracleLib.introspectRuntime { inherit pkgs runtime; }
          else
            introspection;
        t3Binary = runtimeLib.resolveT3Binary runtime;
        policySrc = pkgs.writeText "iced-t3-policy-src.json" (builtins.toJSON document);
        rootCheck = pkgs.writeText "iced-t3-policy-roots.py" rootCheckScript;
      }
      ''
        test -s "$featureReport"
        python3 "$rootCheck" "$introspectionFile" "$policySrc"

        scratch="$(mktemp -d)"
        mkdir "$scratch/home" "$scratch/config" "$scratch/data"
        # `t3 policy check` echoes values even on success: never show stdout.
        if ! env -i \
          HOME="$scratch/home" \
          XDG_CONFIG_HOME="$scratch/config" \
          XDG_DATA_HOME="$scratch/data" \
          NO_COLOR=1 \
          PATH=/usr/bin:/bin \
          "$t3Binary" policy check "$policySrc" >/dev/null; then
          echo "iced-t3: t3 policy check rejected the managed policy (see the error above)" >&2
          exit 1
        fi
        rm -rf "$scratch"

        install -m 0644 "$policySrc" "$out"
      '';

  mkPolicyOptions =
    {
      lib,
      pkgs,
      defaultRuntimePackage,
      allowFromHomeManagerUser ? false,
      descriptionPrefix ? "Native T3 Code managed policy",
    }:
    let
      inherit (lib) mkOption types;
      jsonFormat = pkgs.formats.json { };
    in
    {
      enable = lib.mkEnableOption "${descriptionPrefix} (a locked administrator policy validated against the runtime at build time)";

      runtimePackage = mkOption {
        type = types.package;
        default = defaultRuntimePackage;
        defaultText = lib.literalMD "the configured T3 runtime package";
        description = "T3 runtime whose `t3 policy check` and `t3 policy settings` validate the policy.";
      };

      introspection = mkOption {
        type = types.nullOr types.package;
        default = null;
        description = "Prebuilt introspection JSON for `runtimePackage`. Built from the runtime when null.";
      };

      organization = mkOption {
        type = types.str;
        default = "iced-t3";
        description = "Organization name shown by T3 for the managed policy.";
      };

      supportUrl = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Support URL shown by T3 next to locked settings.";
      };

      settings = mkOption {
        type = types.attrsOf jsonFormat.type;
        default = { };
        example = lib.literalExpression ''
          {
            automaticGitFetchInterval = 60000;
            "storageCleanup.logsAfterDays" = { locked = false; value = 14; };
          }
        '';
        description = ''
          Managed settings keyed by dotted T3 setting name. Each value is either
          `{ locked ? true; value; }` or a raw JSON value, which becomes
          `{ locked = true; value = <raw>; }`. An attrset whose only keys are
          `value` and optionally `locked` is always read as the wrapped form.
          Plaintext secrets are rejected at evaluation time.
        '';
      };

      limits = mkOption {
        type = jsonFormat.type;
        default = { };
        description = "The policy document's `limits` object, passed through as-is.";
      };

      policyFile = mkOption {
        type = types.nullOr types.package;
        readOnly = true;
        description = "The validated policy JSON, or null when the policy is disabled.";
      };
    }
    // lib.optionalAttrs allowFromHomeManagerUser {
      fromHomeManagerUser = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Take the policy from this Home Manager user's `programs.t3.policy` instead of declaring it here.";
      };
    };
in
{
  inherit buildPolicyFile mkPolicyOptions normalizeSetting;
}
