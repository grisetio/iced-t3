{
  pkgs,
  runtimeLib,
  bloodToolchain,
  buildBloodPackage,
  supportedSystems,
  skillDir,
}:
let
  inherit (pkgs) lib;
  source = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../blood
      ../data/secret-rules.json
      ../tests/fixtures/secret-corpus.json
    ];
  };
  iced-t3-bin = buildBloodPackage {
    pname = "iced-t3";
    version = "0.2.0";
    src = source;
    sourceRoot = "source/blood";
    entry = "iced_t3.main";
    binName = "iced-t3";
    doCheck = true;
    postCheck = "blood lint --dead --entry iced_t3.main";
    buildInputs = [ pkgs.sqlite ];
    env.BLOOD_CPU = "generic";
  };

  command =
    {
      name,
      description,
      subcommand ? null,
      tools ? [ ],
    }:
    pkgs.runCommand "${name}-${iced-t3-bin.version}"
      {
        nativeBuildInputs = [ pkgs.makeBinaryWrapper ];
        meta = {
          inherit description;
          mainProgram = name;
          platforms = supportedSystems;
        };
      }
      ''
        makeBinaryWrapper ${iced-t3-bin}/bin/iced-t3 "$out/bin/${name}" \
          --set-default ICED_T3_FACTS ${../releases/upstream.facts.json} \
          --set-default ICED_T3_SECRET_RULES ${../data/secret-rules.json} \
          ${
            lib.optionalString (
              subcommand == "oracle"
            ) "--set-default ICED_T3_CODEC ${../releases/upstream.codec.mjs}"
          } \
          ${lib.optionalString (tools != [ ]) "--prefix PATH : ${lib.makeBinPath tools}"} \
          ${lib.optionalString (subcommand != null) "--add-flag ${subcommand}"}
      '';

  t3-runtime = runtimeLib.mkT3Runtime {
    inherit pkgs;
    release = ../releases/upstream.json;
  };
in
{
  inherit t3-runtime;
  default = t3-runtime;
  blood-toolchain = bloodToolchain;

  iced-t3 = command {
    name = "iced-t3";
    description = "Native CLI for inspecting, freezing and reconciling T3 profiles";
  };

  t3-reconcile = command {
    name = "t3-reconcile";
    subcommand = "reconcile";
    description = "Crash-safe reconciler for writable T3 profile files";
  };

  t3-oracle = command {
    name = "t3-oracle";
    subcommand = "oracle";
    tools = [ pkgs.nodejs-slim_26 ];
    description = "Introspection, validation and compilation of iced-t3 manifests";
  };

  t3-bump = command {
    name = "t3-bump";
    subcommand = "bump";
    tools = [
      pkgs.curl
      pkgs.coreutils
    ];
    description = "Update pinned T3 Code release metadata from GitHub Releases";
  };

  skill =
    pkgs.runCommand "iced-t3-skill"
      {
        meta = {
          description = "Compact coding-agent skill for managing T3 Code with iced-t3";
          platforms = supportedSystems;
        };
      }
      ''
        mkdir -p "$out"
        cp ${skillDir + "/SKILL.md"} "$out/SKILL.md"
      '';
}
