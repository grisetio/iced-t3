{
  description = "Declarative Nix adapter for T3 Code across Home Manager, NixOS, and nix-darwin";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      home-manager,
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
      oracleLib = import ./lib/oracle.nix { inherit runtimeLib; };
      skillDir = ./skills/iced-t3;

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
          checkRuntimeFeatures
          ;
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
        { pkgs, ... }:
        import ./lib/packages.nix {
          inherit
            pkgs
            runtimeLib
            supportedSystems
            skillDir
            ;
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
        { pkgs, ... }:
        {
          default = pkgs.mkShell {
            packages = [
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
      );
    };
}
