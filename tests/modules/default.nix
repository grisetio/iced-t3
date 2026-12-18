# checks.<system>.module-tests: Home Manager, NixOS and nix-darwin module
# tests.
#
# Evaluation checks run in Nix, including Linux and macOS configurations
# evaluated from any host. Everything check.py touches is built with the
# host's own pkgs and runtime, so no remote builder is needed.
{
  self,
  pkgs,
  system,
  nixpkgs,
  home-manager,
  runtime,
  introspection,
  runtimeLib,
  oracleLib,
}:
let
  inherit (pkgs) lib;
  h = import ./helpers.nix { inherit self lib home-manager; };

  suites = {
    home-manager = import ./home-manager.nix {
      inherit
        self
        pkgs
        nixpkgs
        runtimeLib
        h
        ;
    };
    nixos = import ./nixos.nix {
      inherit
        self
        pkgs
        system
        nixpkgs
        home-manager
        runtime
        introspection
        runtimeLib
        oracleLib
        h
        ;
    };
    darwin = import ./darwin.nix {
      inherit
        self
        pkgs
        nixpkgs
        h
        ;
    };
  };

  evalChecks = lib.concatMapAttrs (_: suite: suite.checks) suites;
  failed = builtins.attrNames (lib.filterAttrs (_: ok: !ok) evalChecks);

  plan = pkgs.writeText "iced-t3-module-tests-plan.json" (
    builtins.toJSON (
      {
        src = self;
        schema = ../../manifest/schema.json;
        inherit introspection;
        t3Bin = runtimeLib.resolveT3Binary runtime;
        runtimeOut = runtime;
        oracleBin = "${self.packages.${system}.t3-oracle}/bin/t3-oracle";
        scanner = runtimeLib.featureScanner pkgs;
        inherit (builtins) storeDir;
      }
      // lib.foldl' (acc: suite: acc // suite.plan) { } (builtins.attrValues suites)
    )
  );
in
pkgs.runCommand "iced-t3-module-tests"
  {
    # shasum for the nix-darwin activation script.
    nativeBuildInputs = [
      pkgs.python3
      pkgs.perl
    ];
    evalResult =
      if failed == [ ] then
        "${toString (builtins.length (builtins.attrNames evalChecks))} evaluation checks passed"
      else
        throw "iced-t3 module-tests: ${toString (builtins.length failed)} evaluation check(s) failed:\n  - ${lib.concatStringsSep "\n  - " failed}";
    inherit plan;
    passthru = { inherit evalChecks; };
  }
  ''
    echo "$evalResult"
    PYTHONDONTWRITEBYTECODE=1 python3 ${./check.py} "$plan" | tee report.txt
    { echo "$evalResult"; cat report.txt; } > "$out"
  ''
