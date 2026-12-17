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
  inherit (lib) mkIf mkOption types;
  cfg = config.services.t3;
  packages = self.packages.${pkgs.stdenv.hostPlatform.system};
  secrets = import ./shared/secrets.nix { inherit lib oracleLib; };
  policyLib = import ./shared/policy.nix { inherit runtimeLib oracleLib; };
  policyOptions = policyLib.mkPolicyOptions {
    inherit lib pkgs;
    defaultRuntimePackage = packages.t3-runtime;
    allowFromHomeManagerUser = true;
  };
  homeT3 =
    user:
    if user != null && options ? home-manager && (config.home-manager.users or { }) ? ${user} then
      config.home-manager.users.${user}.programs.t3 or null
    else
      null;
  policy = cfg.policy;
  policyFile =
    if !policy.enable then
      null
    else if policy.fromHomeManagerUser != null then
      (homeT3 policy.fromHomeManagerUser).policyFile or null
    else
      policyLib.buildPolicyFile {
        inherit pkgs lib;
        runtime = policy.runtimePackage;
        inherit (policy)
          introspection
          organization
          supportUrl
          settings
          limits
          ;
      };

  hm = homeT3 cfg.fromHomeManagerUser;
  hmSpec = if hm.enable or false then hm.serverSpec or null else null;
  # Inherit the profile's launch settings, not the user's storage paths or identity.
  inheritedOptions = [
    "runtimePackage"
    "reconcilerPackage"
    "compiledManifest"
    "host"
    "port"
    "tailscaleServe"
    "tailscaleServePort"
    "lan"
    "serverOwnerDb"
    "extraArgs"
  ];
  validEnvironment =
    secrets.assertNoServiceEnvSecrets "services.t3.environment" cfg.environment
    && secrets.assertSafeEnvironmentFile "services.t3.environmentFile" cfg.environmentFile
    &&
      lib.assertMsg (!(cfg.extraServiceConfig ? Environment || cfg.extraServiceConfig ? EnvironmentFile))
        "services.t3: use environment or environmentFile instead of extraServiceConfig for environment variables.";

  # systemd splits unquoted assignments on whitespace and expands % specifiers.
  systemdAssignment =
    name: value:
    let
      entry = "${name}=${value}";
    in
    if builtins.match "[[:alnum:]_.,:/@+=-]+" entry != null then
      entry
    else
      builtins.toJSON (lib.replaceString "%" "%%" entry);

  # tmpfiles.d(5) uses C-style double quotes and expands % specifiers.
  tmpfilesPath =
    dir:
    let
      escaped = lib.replaceStrings [ "\\" "\"" "%" "\n" "\r" ] [ "\\\\" "\\\"" "%%" "\\n" "\\r" ] dir;
    in
    if builtins.match "[[:alnum:]_./-]+" dir != null then dir else "\"${escaped}\"";

  # Quoting alone does not disable systemd's specifier or variable expansion.
  systemdArgument = lib.replaceStrings [ "%" "$" "\\" "\n" "\r" ] [ "%%" "$$" "\\\\" "\\n" "\\r" ];

  reconcileExecArgs = [
    "${cfg.reconcilerPackage}/bin/${cfg.reconcilerPackage.meta.mainProgram or "t3-reconcile"}"
    "exec"
    "--state-dir"
    cfg.stateDir
    "--manifest"
    "${cfg.compiledManifest}"
  ]
  ++ lib.optionals (cfg.serverOwnerDb != null) [
    "--server-owner-db"
    cfg.serverOwnerDb
  ]
  ++ [
    "--"
    (runtimeLib.resolveT3Binary cfg.runtimePackage)
    "serve"
    "--base-dir"
    cfg.baseDir
    "--host"
    cfg.host
    "--port"
    (toString cfg.port)
  ]
  ++ lib.optional cfg.tailscaleServe "--tailscale-serve"
  ++ lib.optionals (cfg.tailscaleServePort != null) [
    "--tailscale-serve-port"
    (toString cfg.tailscaleServePort)
  ]
  ++ lib.optional cfg.lan "--lan"
  ++ cfg.extraArgs;

  option =
    type: default: description:
    mkOption { inherit type default description; };
in
{
  # Forward each input with its original priority. A read-only output must
  # have just one definition, so mirror it instead of forwarding definitions.
  imports = map (
    name: lib.mkAliasOptionModule [ "programs" "t3" "policy" name ] [ "services" "t3" "policy" name ]
  ) (lib.remove "policyFile" (builtins.attrNames policyOptions));

  options.programs.t3.policy.policyFile = policyOptions.policyFile;
  options.services.t3 = {
    policy = policyOptions;
    enable = lib.mkEnableOption "the T3 Code system service";
    serviceName = option types.str "t3" "Name of the systemd service.";
    fromHomeManagerUser =
      option (types.nullOr types.str) null
        "Home Manager user whose T3 server specification supplies defaults.";
    runtimePackage =
      option types.package packages.t3-runtime
        "Package containing the T3 server executable.";
    reconcilerPackage = option (types.nullOr types.package) (packages.t3-reconcile or null
    ) "Package containing t3-reconcile.";
    compiledManifest =
      option (types.nullOr types.package) null
        "Validated manifest to reconcile before starting T3.";
    user = option types.str "t3" "User that runs the server.";
    group = option types.str "t3" "Group that runs the server.";
    createUser = option types.bool false "Create the system user and group for the T3 server.";
    baseDir = option types.str "/var/lib/t3" "Base directory for the T3 server.";
    stateDir =
      option types.str "${cfg.baseDir}/userdata"
        "Directory containing the writable T3 profile.";
    host = option types.str "127.0.0.1" "Address for the T3 server to bind to.";
    port = option types.port 3773 "TCP port for the T3 server.";
    tailscaleServe = lib.mkEnableOption "Tailscale Serve for the T3 server";
    tailscaleServePort = option (types.nullOr types.port) null "Optional Tailscale Serve port.";
    lan = lib.mkEnableOption "LAN access to the T3 server";
    serverOwnerDb = option (types.nullOr types.str) null "Path to the server ownership database.";
    extraArgs = option (types.listOf types.str) [ ] "Additional arguments for t3 serve.";
    slice = option (types.nullOr types.str) null "Optional systemd slice for the server.";
    environment =
      option (types.attrsOf types.str) { }
        "Non-secret environment variables for the server.";
    environmentFile =
      option (types.nullOr types.str) null
        "Runtime path to a systemd environment file outside the Nix store.";
    logStdout = option types.bool false "Log server stdout, which can include pairing tokens.";
    restart = option types.str "on-failure" "Restart policy for systemd.";
    restartSec =
      option types.ints.positive 5
        "Seconds for systemd to wait before restarting the server.";
    extraServiceConfig = option types.attrs { } "Additional systemd Service settings.";
  };

  config = lib.mkMerge [
    {
      services.t3.policy.policyFile = policyFile;
      programs.t3.policy.policyFile = policyFile;
    }
    (mkIf policy.enable {
      assertions = [
        {
          assertion = policy.fromHomeManagerUser == null || policyFile != null;
          message = "services.t3.policy.fromHomeManagerUser requires a Home Manager user with programs.t3.enable and programs.t3.policy.enable to provide a policyFile.";
        }
        {
          assertion =
            policy.fromHomeManagerUser == null
            || (policy.settings == { } && policy.limits == { } && policy.supportUrl == null);
          message = "services.t3.policy: do not set local settings, limits, or supportUrl alongside fromHomeManagerUser (the Home Manager user's policyFile is used verbatim).";
        }
      ];
      environment.etc."t3code/policy.json" = mkIf (policyFile != null) {
        source = policyFile;
        mode = "0644";
      };
    })
    (mkIf (cfg.enable && hmSpec != null) {
      services.t3 = lib.genAttrs inheritedOptions (name: lib.mkDefault hmSpec.${name}) // {
        environment = lib.mapAttrs (_: lib.mkDefault) (removeAttrs hmSpec.environment [ "T3CODE_HOME" ]);
      };
    })
    (mkIf cfg.enable {
      services.t3.environment.T3CODE_HOME = lib.mkDefault cfg.baseDir;
      assertions = [
        {
          assertion = cfg.fromHomeManagerUser == null || hmSpec != null;
          message = "services.t3.fromHomeManagerUser requires a Home Manager user with programs.t3.enable and a serverSpec.";
        }
        {
          assertion = hmSpec == null || !hmSpec.enable || hmSpec.packageOnly;
          message = "services.t3.fromHomeManagerUser cannot share a live user service. Disable programs.t3.server.enable or set programs.t3.server.packageOnly.";
        }
        {
          assertion = cfg.reconcilerPackage != null;
          message = "services.t3 requires a reconcilerPackage from NixOS or Home Manager.";
        }
        {
          assertion = cfg.compiledManifest != null;
          message = "services.t3 requires a compiledManifest from NixOS or Home Manager.";
        }
        {
          assertion = cfg.stateDir == "${cfg.baseDir}/userdata";
          message = "services.t3.stateDir must be ${cfg.baseDir}/userdata for the managed T3 server.";
        }
        {
          assertion = cfg.tailscaleServePort == null || cfg.tailscaleServe;
          message = "services.t3.tailscaleServePort requires tailscaleServe.";
        }
        {
          assertion = validEnvironment;
          message = "Invalid services.t3 environment.";
        }
      ];

      users.groups.${cfg.group} = mkIf cfg.createUser { };
      users.users.${cfg.user} = mkIf cfg.createUser {
        isSystemUser = true;
        inherit (cfg) group;
        home = cfg.baseDir;
      };
      systemd.tmpfiles.rules = map (dir: "d ${tmpfilesPath dir} 0700 ${cfg.user} ${cfg.group} -") [
        cfg.baseDir
        cfg.stateDir
      ];
      systemd.services.${cfg.serviceName} =
        mkIf (cfg.reconcilerPackage != null && cfg.compiledManifest != null)
          {
            description = "T3 Code server (iced-t3)";
            after = [ "network-online.target" ];
            wantedBy = [ "multi-user.target" ];
            serviceConfig =
              assert validEnvironment;
              {
                ExecStart = lib.escapeShellArgs (map systemdArgument reconcileExecArgs);
                User = cfg.user;
                Group = cfg.group;
                UMask = "0077";
                Restart = cfg.restart;
                RestartSec = cfg.restartSec;
                StandardOutput = if cfg.logStdout then "journal" else "null";
                StandardError = "journal";
                Environment = lib.mapAttrsToList systemdAssignment cfg.environment;
              }
              // lib.optionalAttrs (cfg.slice != null) { Slice = cfg.slice; }
              // lib.optionalAttrs (cfg.environmentFile != null) { EnvironmentFile = cfg.environmentFile; }
              // cfg.extraServiceConfig;
          };
    })
  ];
}
