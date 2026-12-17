{
  self,
  runtimeLib,
  oracleLib,
}:
{
  config,
  lib,
  pkgs,
  options,
  ...
}:
let
  cfg = config.programs.t3.policy;
  policyLib = import ./shared/policy.nix { inherit runtimeLib oracleLib; };
  user = cfg.fromHomeManagerUser;
  policyFile =
    if !cfg.enable then
      null
    else if user != null then
      if options ? home-manager && (config.home-manager.users or { }) ? ${user} then
        config.home-manager.users.${user}.programs.t3.policyFile or null
      else
        null
    else
      policyLib.buildPolicyFile {
        inherit pkgs lib;
        runtime = cfg.runtimePackage;
        inherit (cfg)
          introspection
          organization
          supportUrl
          settings
          limits
          ;
      };

  installPolicy = ''
    if [ -L "$dir" ]; then
      echo "iced-t3: refusing symlink at $dir" >&2
      exit 1
    fi
    mkdir -p "$dir"
    chown root:wheel "$dir"
    chmod 0755 "$dir"
    for file in "$target" "$marker"; do
      if [ -L "$file" ] || { [ -e "$file" ] && [ ! -f "$file" ]; }; then
        echo "iced-t3: refusing symlink or non-regular file at $file" >&2
        exit 1
      fi
    done
    tmp=$(mktemp "$dir/.policy.json.XXXXXXXX")
    markerTmp=
    trap 'rm -f "$tmp" "$markerTmp"' EXIT
    markerTmp=$(mktemp "$dir/.iced-t3-managed-policy.XXXXXXXX")
    cat ${lib.escapeShellArg "${policyFile}"} > "$tmp"
    chown root:wheel "$tmp" "$markerTmp"
    chmod 0644 "$tmp"
    shasum -a 256 < "$tmp" > "$markerTmp"
    mv -f "$tmp" "$target"
    mv -f "$markerTmp" "$marker"
  '';
  # A marker can outlive the policy if another manager takes over the file.
  removePolicy = ''
    if [ ! -L "$dir" ] && [ ! -L "$marker" ] && [ -f "$marker" ]; then
      if [ ! -L "$target" ] && [ -f "$target" ]; then
        digest=$(shasum -a 256 < "$target")
        if [ "$digest" = "$(cat "$marker")" ]; then
          rm -f "$target"
        fi
      fi
      rm -f "$marker"
    fi
  '';
in
{
  options.programs.t3.policy =
    policyLib.mkPolicyOptions {
      inherit lib pkgs;
      defaultRuntimePackage = self.packages.${pkgs.stdenv.hostPlatform.system}.t3-runtime;
      allowFromHomeManagerUser = true;
    }
    // {
      removeManagedOnDisable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Remove the policy on disable if it still matches the file installed by iced-t3.";
      };
    };

  config = {
    programs.t3.policy.policyFile = policyFile;
    assertions = [
      {
        assertion = !cfg.enable || user == null || policyFile != null;
        message = "programs.t3.policy.fromHomeManagerUser requires a Home Manager user with programs.t3.enable and programs.t3.policy.enable to provide a policyFile.";
      }
      {
        assertion =
          !cfg.enable || user == null || (cfg.settings == { } && cfg.limits == { } && cfg.supportUrl == null);
        message = "programs.t3.policy: do not set local settings, limits, or supportUrl alongside fromHomeManagerUser (the Home Manager user's policyFile is used verbatim).";
      }
    ];
    system.activationScripts.postActivation.text =
      lib.mkIf (if cfg.enable then policyFile != null else cfg.removeManagedOnDisable)
        (
          lib.mkAfter ''
            (
              set -e
              dir="/Library/Application Support/T3Code"
              target="$dir/policy.json"
              marker="$dir/.iced-t3-managed-policy"
              ${if cfg.enable then installPolicy else removePolicy}
            )
          ''
        );
  };
}
