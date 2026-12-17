# nix-darwin module tests through `lib.evalModules` and a minimal stub of the
# nix-darwin options the module writes to.
#
# Every host evaluates the module twice: with its native pkgs (the policy
# builds and check.py replays the activation script) and with aarch64-darwin
# pkgs (attributes only).
{
  self,
  pkgs,
  nixpkgs,
  h,
}:
let
  inherit (pkgs) lib;
  darwinPkgs = nixpkgs.legacyPackages.aarch64-darwin;

  darwinStub =
    { lib, ... }:
    {
      options = {
        assertions = lib.mkOption {
          type = lib.types.listOf lib.types.unspecified;
          default = [ ];
        };
        system.activationScripts.postActivation.text = lib.mkOption {
          type = lib.types.lines;
          default = "";
        };
        # Home Manager users are given as already evaluated configurations.
        home-manager.users = lib.mkOption {
          type = lib.types.attrsOf lib.types.raw;
          default = { };
        };
      };
    };

  mkDarwin =
    evalPkgs: modules:
    (lib.evalModules {
      modules = [
        self.darwinModules.default
        darwinStub
        { _module.args.pkgs = evalPkgs; }
      ]
      ++ modules;
    }).config;

  policy = {
    organization = "Iced Test Corp";
    supportUrl = "https://example.com/support";
    settings.automaticGitFetchInterval = 60000;
    limits.telemetry = false;
  };

  installMarkers = [
    ''dir="/Library/Application Support/T3Code"''
    ''target="$dir/policy.json"''
    ''marker="$dir/.iced-t3-managed-policy"''
    "iced-t3: refusing symlink at $dir"
    "iced-t3: refusing symlink or non-regular file at $file"
    ''chmod 0755 "$dir"''
    ''chmod 0644 "$tmp"''
    ''shasum -a 256 < "$tmp" > "$markerTmp"''
    ''mv -f "$tmp" "$target"''
  ];
  removeMarkers = [
    ''if [ ! -L "$dir" ] && [ ! -L "$marker" ] && [ -f "$marker" ]; then''
    ''digest=$(shasum -a 256 < "$target")''
    ''if [ "$digest" = "$(cat "$marker")" ]; then''
    ''rm -f "$target"''
  ];

  scenarios =
    evalPkgs:
    let
      home = h.mkHome evalPkgs [
        {
          programs.t3 = {
            enable = true;
            policy = policy // {
              enable = true;
            };
          };
        }
      ];
    in
    rec {
      off = mkDarwin evalPkgs [ ];
      offKeep = mkDarwin evalPkgs [ { programs.t3.policy.removeManagedOnDisable = false; } ];
      direct = mkDarwin evalPkgs [
        {
          programs.t3.policy = policy // {
            enable = true;
          };
        }
      ];
      fromHome = mkDarwin evalPkgs [
        {
          home-manager.users.alice = home;
          programs.t3.policy = {
            enable = true;
            fromHomeManagerUser = "alice";
          };
        }
      ];
      fromHomeWithLocal = mkDarwin evalPkgs [
        {
          home-manager.users.alice = home;
          programs.t3.policy = {
            enable = true;
            fromHomeManagerUser = "alice";
            limits.telemetry = false;
          };
        }
      ];
      fromMissingHome = mkDarwin evalPkgs [
        {
          programs.t3.policy = {
            enable = true;
            fromHomeManagerUser = "alice";
          };
        }
      ];
      homePolicy = home.programs.t3.policyFile;
    };

  text = cfg: cfg.system.activationScripts.postActivation.text;

  checksFor =
    label: s:
    lib.mapAttrs' (n: v: lib.nameValuePair "darwin-${label}: ${n}" v) {
      "policy is off by default with marker-guarded cleanup" =
        s.off.programs.t3.policy.policyFile == null
        && h.hasAll (text s.off) removeMarkers
        && !(lib.hasInfix "mv -f" (text s.off))
        && !(lib.hasInfix "chmod" (text s.off))
        && h.failingMessages s.off == [ ];
      "cleanup is skipped when removeManagedOnDisable = false" = text s.offKeep == "";
      "direct policy installs a regular 0644 file with a SHA-256 marker" =
        s.direct.programs.t3.policy.policyFile != null
        && h.hasAll (text s.direct) (installMarkers ++ [ "${s.direct.programs.t3.policy.policyFile}" ])
        && !(lib.hasInfix "digest=" (text s.direct))
        && h.failingMessages s.direct == [ ];
      "fromHomeManagerUser installs the user's policy" =
        "${s.fromHome.programs.t3.policy.policyFile}" == "${s.homePolicy}"
        && h.hasAll (text s.fromHome) (installMarkers ++ [ "${s.homePolicy}" ])
        && h.failingMessages s.fromHome == [ ];
      "fromHomeManagerUser without a user policy fails" =
        s.fromMissingHome.programs.t3.policy.policyFile == null
        && text s.fromMissingHome == ""
        && h.assertionFails s.fromMissingHome [ "programs.t3.policy.fromHomeManagerUser requires" ];
      "fromHomeManagerUser rejects local policy overrides" = h.assertionFails s.fromHomeWithLocal [
        "do not set local settings, limits, or supportUrl alongside fromHomeManagerUser"
      ];
    };

  native = scenarios pkgs;
in
{
  checks = checksFor "native" native // checksFor "aarch64-darwin" (scenarios darwinPkgs);

  plan.darwin = {
    policyFile = native.direct.programs.t3.policy.policyFile;
    homePolicyFile = native.homePolicy;
    install = text native.direct;
    remove = text native.off;
  };
}
