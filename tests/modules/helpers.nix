{
  self,
  lib,
  home-manager,
}:
rec {
  homeDirectory =
    evalPkgs: if evalPkgs.stdenv.hostPlatform.isDarwin then "/Users/alice" else "/home/alice";

  homeLib = evalPkgs: import "${home-manager}/modules/lib/stdlib-extended.nix" evalPkgs.lib;

  evalHome =
    homeManagerArgs: evalPkgs: modules:
    let
      hmLib = homeLib evalPkgs;
    in
    (hmLib.evalModules {
      class = "homeManager";
      specialArgs.modulesPath = "${home-manager}/modules";
      modules =
        import "${home-manager}/modules/modules.nix" (
          homeManagerArgs
          // {
            pkgs = evalPkgs;
            lib = hmLib;
          }
        )
        ++ [
          self.homeManagerModules.default
          {
            home = {
              username = "alice";
              homeDirectory = homeDirectory evalPkgs;
              stateVersion = "25.05";
            };
          }
        ]
        ++ modules;
    }).config;

  mkHome = evalHome { };
  mkMinimalHome = evalHome { minimal = true; };

  failingMessages = cfg: map (a: a.message) (lib.filter (a: !a.assertion) cfg.assertions);

  assertionFails =
    cfg: substrings: lib.any (m: lib.all (s: lib.hasInfix s m) substrings) (failingMessages cfg);

  noFailures = prefix: cfg: !(lib.any (lib.hasInfix prefix) (failingMessages cfg));

  throws = value: !(builtins.tryEval (builtins.seq value true)).success;
  evaluates = value: (builtins.tryEval (builtins.seq value true)).success;

  hasAll =
    text: substrings:
    let
      plain = builtins.unsafeDiscardStringContext;
    in
    lib.all (s: lib.hasInfix (plain s) (plain text)) substrings;

  findOp =
    manifest: path:
    let
      matches = lib.filter (op: op.path == path) manifest.operations;
    in
    if builtins.length matches == 1 then
      builtins.head matches
    else
      throw "module-tests: expected exactly one operation at ${builtins.toJSON path}, found ${toString (builtins.length matches)}";

  hasOp = manifest: path: lib.any (op: op.path == path) manifest.operations;

  normalizeFeatures =
    runtimeLib: features:
    map (
      f:
      if builtins.isString f then
        {
          name = f;
          markers = runtimeLib.defaultFeatureMarkers.${f};
        }
      else
        f
    ) features;
}
