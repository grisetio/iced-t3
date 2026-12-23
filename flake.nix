{
  description = "Declarative Nix adapter for T3 Code across Home Manager, NixOS, and nix-darwin";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    blood-nix = {
      url = "github:grisetio/blood-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      home-manager,
      blood-nix,
    }:
    let
      supportedSystems = [
        "aarch64-darwin"
        "x86_64-linux"
        "aarch64-linux"
      ];

      forAllSystems =
        f:
        nixpkgs.lib.genAttrs supportedSystems (
          system:
          f {
            inherit system;
            pkgs = nixpkgs.legacyPackages.${system};
          }
        );

      runtimeLib = import ./lib/runtime.nix;
      secrets = import ./modules/shared/secrets.nix { inherit (nixpkgs) lib; };
      oracleLib = import ./lib/oracle.nix {
        inherit runtimeLib;
        inherit (nixpkgs) lib;
        inherit (self) packages;
      };
      skillDir = ./skills/iced-t3;

      checkSecretCorpus =
        pkgs:
        let
          corpus = builtins.fromJSON (builtins.readFile ./tests/fixtures/secret-corpus.json);
          matches =
            expected: case:
            let
              check =
                guard:
                let
                  result = builtins.tryEval (guard {
                    operations = [ case ];
                  });
                in
                result.success == expected && (!expected || result.value);
            in
            check secrets.assertNoManifestSecrets && check self.lib.assertNoManifestSecrets;
          failures =
            builtins.filter (case: !matches true case) corpus.allow
            ++ builtins.filter (case: !matches false case) corpus.reject;
        in
        if failures == [ ] then
          pkgs.writeText "iced-t3-secret-corpus" "${toString (builtins.length corpus.allow)} allowed, ${toString (builtins.length corpus.reject)} rejected"
        else
          throw "iced-t3: secret guard disagrees with corpus: ${
            pkgs.lib.concatMapStringsSep ", " (case: case.id) failures
          }";

      modulesFor = path: rec {
        default = import path { inherit self runtimeLib oracleLib; };
        t3 = default;
      };
    in
    {
      lib = {
        inherit (runtimeLib)
          defaultFeatureMarkers
          resolveT3Binary
          mkT3Runtime
          withCustomClient
          checkRuntimeFeatures
          ;
        inherit (secrets) secretRules;
        upstreamFacts = builtins.fromJSON (builtins.readFile ./releases/upstream.facts.json);
        featureMarkers = runtimeLib.defaultFeatureMarkers;
        inherit (oracleLib)
          introspectRuntime
          validateManifest
          compileManifest
          assertNoManifestSecrets
          ;
        manifestSchema = ./manifest/schema.json;
        inherit skillDir;
      };

      homeManagerModules = modulesFor ./modules/home-manager.nix;
      nixosModules = modulesFor ./modules/nixos.nix;
      darwinModules = modulesFor ./modules/darwin.nix;

      packages = forAllSystems (
        { pkgs, system }:
        import ./lib/packages.nix {
          inherit
            pkgs
            runtimeLib
            supportedSystems
            skillDir
            ;
          bloodToolchain = blood-nix.packages.${system}.blood;
          inherit (blood-nix.lib.${system}) buildBloodPackage;
        }
      );

      templates.default = {
        path = ./templates/default;
        description = "Starter Home Manager flake configured with iced-t3";
      };

      formatter = forAllSystems (
        { pkgs, ... }:
        pkgs.writeShellApplication {
          name = "iced-t3-fmt";
          runtimeInputs = [
            pkgs.findutils
            pkgs.nixfmt
          ];
          text = ''
            if [ "$#" -gt 0 ]; then
              exec nixfmt "$@"
            fi
            find . \( -name .git -o -name .work -o -name .direnv \) -prune -o -type f -name '*.nix' -exec nixfmt {} +
          '';
        }
      );

      devShells = forAllSystems (
        { pkgs, system }:
        {
          default = pkgs.mkShell {
            packages = [
              self.packages.${system}.blood-toolchain
              pkgs.nodejs-slim_26
              pkgs.sqlite
              pkgs.curl
              pkgs.python3
              pkgs.gitMinimal
              pkgs.nixfmt
              pkgs.just
              pkgs.jq
              pkgs.deadnix
              pkgs.statix
              pkgs.actionlint
              pkgs.shellcheck
              pkgs.zizmor
            ];
          };
        }
      );

      checks = forAllSystems (
        { pkgs, system }:
        import ./tests/checks.nix {
          inherit
            self
            pkgs
            system
            nixpkgs
            home-manager
            runtimeLib
            oracleLib
            ;
        }
        // {
          secret-corpus = checkSecretCorpus pkgs;
        }
      );
    };
}
