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
  inherit (pkgs.stdenv.hostPlatform) isDarwin;
  cfg = config.programs.t3;
  inherit (cfg) server;
  managedServer = server.enable && !server.packageOnly;
  hasReconciler = cfg.reconcilerPackage != null;
  needsReconciler =
    cfg.desktop.enable
    || server.enable
    || server.packageOnly
    || cfg.activation.enable
    || cfg.helpers.enable;
  secrets = import ./shared/secrets.nix { inherit lib; };
  policyLib = import ./shared/policy.nix { inherit runtimeLib oracleLib; };
  compiler = import ./shared/compiler.nix {
    inherit lib pkgs;
    upstreamRuntime = self.packages.${pkgs.stdenv.hostPlatform.system}.t3-runtime;
  };
  compiled = compiler.compile cfg;

  resolvedIntrospection =
    if cfg.enable then
      if cfg.runtime.introspection != null then
        cfg.runtime.introspection
      else
        oracleLib.introspectRuntime {
          inherit pkgs;
          runtime = cfg.runtime.package;
        }
    else
      null;
  compiledManifest =
    if cfg.enable then
      oracleLib.compileManifest {
        inherit pkgs;
        runtime = cfg.runtime.package;
        manifest = compiled.rawManifest;
        introspection = resolvedIntrospection;
        inherit (compiled) requiredFeatures;
        inherit (cfg.desktop) allowUnknownClientKeys;
      }
    else
      null;
  policyFile =
    if cfg.enable && cfg.policy.enable then
      policyLib.buildPolicyFile {
        inherit pkgs lib;
        runtime = cfg.policy.runtimePackage;
        inherit (cfg.policy)
          introspection
          organization
          supportUrl
          settings
          limits
          ;
      }
    else
      null;

  reconcilerBin = "${cfg.reconcilerPackage}/bin/${
    cfg.reconcilerPackage.meta.mainProgram or "t3-reconcile"
  }";
  ownerArgs = lib.optionals (server.serverOwnerDb != null) [
    "--server-owner-db"
    server.serverOwnerDb
  ];
  reconcileArgs =
    command:
    [
      reconcilerBin
      command
      "--state-dir"
      cfg.stateDir
      "--manifest"
      "${compiledManifest}"
    ]
    ++ lib.optionals (command != "diff") ownerArgs;
  serverArgs = runtimeLib.serverArgs lib cfg.baseDir server;
  reconcileExecArgs = lib.optionals hasReconciler (
    reconcileArgs "exec"
    ++ [
      "--"
      (runtimeLib.resolveT3Binary cfg.runtime.package)
    ]
    ++ serverArgs
  );
  watchDesktop = cfg.enable && cfg.desktop.enable && hasReconciler;
  desktopRetry = pkgs.writeShellScript "iced-t3-desktop-retry" ''
    for delay in 1 2 4; do
      ${lib.escapeShellArgs (reconcileArgs "apply")} && exit 0
      status=$?
      if [ "$status" -ne 3 ]; then exit "$status"; fi
      ${pkgs.coreutils}/bin/sleep "$delay"
    done
    exec ${lib.escapeShellArgs (reconcileArgs "apply")}
  '';
  cliReconciler =
    if ownerArgs == [ ] then
      reconcilerBin
    else
      pkgs.writeShellScript "iced-t3-profile-reconciler" ''
        case "$1" in
          apply|adopt|exec)
            command=$1
            shift
            exec ${lib.escapeShellArg reconcilerBin} "$command" ${lib.escapeShellArgs ownerArgs} "$@"
            ;;
          *) exec ${lib.escapeShellArg reconcilerBin} "$@" ;;
        esac
      '';
  wrapperPackage =
    if cfg.enable && hasReconciler then
      assert validEnvironment;
      pkgs.writeShellScriptBin "iced-t3-server" ''
        exec ${lib.escapeShellArgs reconcileExecArgs}
      ''
    else
      null;
  helper =
    command:
    pkgs.writeShellScriptBin "iced-t3-${command}" ''
      exec ${lib.escapeShellArgs (reconcileArgs command)} "$@"
    '';
  cliPackage = self.packages.${pkgs.stdenv.hostPlatform.system}.iced-t3;
  cliHelper = pkgs.writeShellScriptBin "iced-t3" ''
    export ICED_T3_STATE_DIR=${lib.escapeShellArg cfg.stateDir}
    export ICED_T3_MANIFEST=${lib.escapeShellArg "${compiledManifest}"}
    export ICED_T3_INTROSPECTION=${lib.escapeShellArg "${resolvedIntrospection}"}
    export ICED_T3_RECONCILER=${lib.escapeShellArg "${cliReconciler}"}
    ${
      lib.optionalString (server.serverOwnerDb != null) ''
        export ICED_T3_SERVER_OWNER_DB=${lib.escapeShellArg server.serverOwnerDb}
      ''
    }exec ${lib.escapeShellArg "${cliPackage}/bin/iced-t3"} "$@"
  '';

  serverEnvironment =
    lib.optionalAttrs cfg.exportHomeEnv { T3CODE_HOME = cfg.baseDir; }
    // lib.optionalAttrs (compiled.sensitiveInstances != [ ]) {
      T3CODE_SENSITIVE_PROVIDER_INSTANCES = lib.concatStringsSep "," compiled.sensitiveInstances;
    }
    // lib.optionalAttrs (compiled.selfTextGenerationInstances != [ ]) {
      T3CODE_SELF_TEXT_GENERATION_PROVIDER_INSTANCES = lib.concatStringsSep "," compiled.selfTextGenerationInstances;
    }
    // server.environment;
  validEnvironment =
    secrets.assertNoServiceSecrets "programs.t3.server" (server // { environment = serverEnvironment; })
    &&
      lib.assertMsg
        (
          !(
            server.extraServiceConfig ? Environment
            || server.extraServiceConfig ? EnvironmentFile
            || server.extraServiceConfig ? EnvironmentVariables
          )
        )
        "programs.t3.server: use environment or environmentFile instead of extraServiceConfig for environment variables.";

  prepareDirectories = ''
    umask 077
    for dir in ${
      lib.escapeShellArgs [
        cfg.baseDir
        cfg.stateDir
      ]
    }; do
      while [[ "$dir" == */ && "$dir" != / ]]; do dir="''${dir%/}"; done
      if [ -L "$dir" ]; then
        echo "iced-t3: refusing symlink at $dir" >&2
        exit 1
      fi
      run mkdir -p -- "$dir"
    done
  '';

  option =
    type: default: description:
    mkOption { inherit type default description; };
in
{
  imports = [
    (import ./shared/options.nix { inherit self runtimeLib oracleLib; })
  ];

  options.programs.t3 = {
    helpers.enable = option types.bool (
      cfg.enable && hasReconciler
    ) "Install the iced-t3 command and its iced-t3-diff and iced-t3-adopt compatibility aliases.";
    activation.enable = option types.bool (
      cfg.enable
      && hasReconciler
      && !server.packageOnly
      && (!server.enable || compiled.hasNonServerTargets)
    ) "Reconcile the writable T3 profile during Home Manager activation.";
    server = {
      enable = lib.mkEnableOption "the T3 Code user service";
      packageOnly =
        option types.bool false
          "Export the server wrapper and specification without starting a user service.";
      serviceName = option types.str "t3" "Name of the user service.";
      host = option types.str "127.0.0.1" "Address for the T3 server to bind to.";
      port = option types.port 3773 "TCP port for the T3 server.";
      tailscaleServe = lib.mkEnableOption "Tailscale Serve for the T3 server";
      tailscaleServePort = option (types.nullOr types.port) null "Optional Tailscale Serve port.";
      lan = lib.mkEnableOption "LAN access to the T3 server";
      serverOwnerDb = option (types.nullOr types.str) null "Path to the server ownership database.";
      extraArgs = option (types.listOf types.str) [ ] "Additional arguments for t3 serve.";
      environment =
        option (types.attrsOf types.str) { }
          "Non-secret environment variables for the server.";
      environmentFile =
        option (types.nullOr types.str) null
          "Runtime path to a systemd environment file outside the Nix store.";
      workingDirectory =
        option types.str config.home.homeDirectory
          "Working directory for the T3 server.";
      logStdout = option types.bool false "Log server stdout, which can include pairing tokens.";
      stdoutLogPath =
        option types.str "${cfg.baseDir}/launchd.out.log"
          "Path for launchd stdout when logging is enabled.";
      stderrLogPath = option types.str "${cfg.baseDir}/launchd.err.log" "Path for launchd stderr.";
      keepAlive = option types.bool true "Have launchd keep the server running.";
      runAtLoad = option types.bool true "Run the server when launchd loads the agent.";
      restart = option types.str "on-failure" "Restart policy for systemd.";
      restartSec =
        option types.ints.positive 5
          "Seconds for systemd to wait before restarting the server.";
      extraServiceConfig = option types.attrs { } "Additional systemd Service or launchd agent settings.";
    };
  };

  config = lib.mkMerge [
    {
      programs.t3 = {
        inherit compiledManifest wrapperPackage policyFile;
        policy.policyFile = policyFile;
        resolvedRoles = if cfg.enable then compiled.resolvedRoles else { };
        rawManifest = if cfg.enable then compiled.rawManifest else { };
        sensitiveInstances = if cfg.enable then compiled.sensitiveInstances else [ ];
        selfTextGenerationInstances = if cfg.enable then compiled.selfTextGenerationInstances else [ ];
        effectiveRequiredFeatures = if cfg.enable then compiled.requiredFeatures else [ ];
        serverSpec =
          if cfg.enable then
            assert validEnvironment;
            {
              inherit (server)
                enable
                packageOnly
                serviceName
                host
                port
                tailscaleServe
                tailscaleServePort
                lan
                serverOwnerDb
                extraArgs
                logStdout
                ;
              inherit wrapperPackage compiledManifest;
              runtimePackage = cfg.runtime.package;
              inherit (cfg) reconcilerPackage baseDir stateDir;
              environment = serverEnvironment;
              command = reconcileExecArgs;
              inherit (compiled) sensitiveInstances selfTextGenerationInstances;
            }
          else
            { };
      };
    }
    (mkIf cfg.enable {
      assertions = compiled.assertions ++ [
        {
          assertion = !needsReconciler || hasReconciler;
          message = "programs.t3.reconcilerPackage must be set to enable Desktop, the T3 server, packageOnly, activation or helpers.";
        }
        {
          assertion = !managedServer || cfg.stateDir == "${cfg.baseDir}/userdata";
          message = "programs.t3.stateDir must be ${cfg.baseDir}/userdata for the managed T3 server.";
        }
        {
          assertion = server.tailscaleServePort == null || server.tailscaleServe;
          message = "programs.t3.server.tailscaleServePort requires tailscaleServe.";
        }
        {
          assertion = !isDarwin || server.environmentFile == null;
          message = "programs.t3.server.environmentFile is not supported by launchd.";
        }
        {
          assertion = validEnvironment;
          message = "Invalid programs.t3.server environment.";
        }
      ];

      home = {
        packages = lib.optionals (cfg.helpers.enable && hasReconciler) [
          cliHelper
          (helper "diff")
          (helper "adopt")
        ];
        sessionVariables = mkIf cfg.exportHomeEnv { T3CODE_HOME = cfg.baseDir; };
        activation = {
          iced-t3-reconcile = mkIf (cfg.activation.enable && hasReconciler) (
            lib.hm.dag.entryAfter [ "writeBoundary" ] ''
              (
                ${prepareDirectories}
                run ${lib.escapeShellArgs (reconcileArgs "apply")}
              )
            ''
          );
          iced-t3-launchd-directories = mkIf (isDarwin && managedServer && !cfg.activation.enable) (
            lib.hm.dag.entryAfter [ "writeBoundary" ] ''
              (
                ${prepareDirectories}
              )
            ''
          );
        };
      };
    })
    (lib.optionalAttrs (options ? systemd.user.paths) {
      systemd.user = mkIf (watchDesktop && !isDarwin) {
        paths.iced-t3-desktop = {
          Unit.Description = "Watch for T3 Desktop exit";
          Path.PathChanged = lib.replaceString "%" "%%" cfg.desktop.lockPath;
          Install.WantedBy = [ "default.target" ];
        };
        services.iced-t3-desktop = {
          Unit.Description = "Apply deferred T3 Desktop settings";
          Service = {
            Type = "oneshot";
            ExecStart = "${desktopRetry}";
            UMask = "0077";
          };
          Install.WantedBy = [ "default.target" ];
        };
      };
    })
    (lib.optionalAttrs (options ? launchd.agents) {
      launchd.agents.iced-t3-desktop = mkIf (watchDesktop && isDarwin) {
        enable = true;
        config = {
          ProgramArguments = [ "${desktopRetry}" ];
          WatchPaths = [
            cfg.desktop.lockPath
            (dirOf cfg.desktop.lockPath)
          ];
          RunAtLoad = true;
          ThrottleInterval = 5;
          Umask = 63;
        };
      };
    })
    (lib.optionalAttrs (options ? systemd.user.services) {
      systemd.user.services = mkIf (cfg.enable && managedServer && hasReconciler && !isDarwin) {
        ${server.serviceName} = {
          Unit.Description = "T3 Code server (iced-t3)";
          Service =
            assert validEnvironment;
            {
              ExecStart = "${wrapperPackage}/bin/iced-t3-server";
              Environment = lib.mapAttrsToList (runtimeLib.systemdAssignment lib) serverEnvironment;
              WorkingDirectory = server.workingDirectory;
              Restart = server.restart;
              RestartSec = server.restartSec;
              UMask = "0077";
              StandardOutput = if server.logStdout then "journal" else "null";
              StandardError = "journal";
            }
            // lib.optionalAttrs (server.environmentFile != null) {
              EnvironmentFile = server.environmentFile;
            }
            // server.extraServiceConfig;
          Install.WantedBy = [ "default.target" ];
        };
      };
    })
    (lib.optionalAttrs (options ? launchd.agents) {
      launchd.agents = mkIf (cfg.enable && managedServer && hasReconciler && isDarwin) {
        ${server.serviceName} = {
          enable = true;
          config =
            assert validEnvironment;
            {
              ProgramArguments = reconcileExecArgs;
              EnvironmentVariables = {
                HOME = config.home.homeDirectory;
              }
              // serverEnvironment;
              WorkingDirectory = server.workingDirectory;
              KeepAlive = server.keepAlive;
              RunAtLoad = server.runAtLoad;
              Umask = 63;
              StandardOutPath = if server.logStdout then server.stdoutLogPath else "/dev/null";
              StandardErrorPath = server.stderrLogPath;
            }
            // server.extraServiceConfig;
        };
      };
    })
  ];
}
