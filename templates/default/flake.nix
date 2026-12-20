{
  description = "Home Manager with iced-t3";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    iced-t3 = {
      url = "github:grisetio/iced-t3";
      inputs = {
        nixpkgs.follows = "nixpkgs";
        home-manager.follows = "home-manager";
      };
    };
  };

  outputs =
    {
      nixpkgs,
      home-manager,
      iced-t3,
      ...
    }:
    let
      username = "alice";
      mkHome =
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          homeRoot = if pkgs.stdenv.hostPlatform.isDarwin then "/Users" else "/home";
        in
        home-manager.lib.homeManagerConfiguration {
          inherit pkgs;
          modules = [
            iced-t3.homeManagerModules.default
            {
              home = {
                inherit username;
                homeDirectory = "${homeRoot}/${username}";
                stateVersion = "26.05";
              };
              programs.t3 = {
                enable = true;
                settings.default.branchNamePrefix = "feat";
              };
            }
          ];
        };
      homes = nixpkgs.lib.genAttrs (builtins.attrNames iced-t3.packages) mkHome;
    in
    {
      homeConfigurations = homes // {
        default = homes.aarch64-darwin;
      };
      checks = nixpkgs.lib.genAttrs (builtins.attrNames iced-t3.packages) (system: {
        t3 = homes.${system}.config.programs.t3.compiledManifest;
      });
    };
}
