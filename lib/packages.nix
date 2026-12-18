{
  pkgs,
  runtimeLib,
  supportedSystems,
  skillDir,
}:
let
  pythonSource =
    name: path:
    builtins.path {
      inherit name path;
      filter =
        file: type:
        !(type == "directory" && baseNameOf file == "__pycache__") && !(pkgs.lib.hasSuffix ".pyc" file);
    };

  reconcilerSource = pythonSource "iced-t3-reconciler" ../reconciler;
  cliSource = pythonSource "iced-t3-cli" ../cli;

  mkPythonCommand =
    {
      name,
      description,
      installPhase,
    }:
    pkgs.stdenvNoCC.mkDerivation {
      pname = name;
      version = "0.1.0";
      dontUnpack = true;
      dontConfigure = true;
      dontBuild = true;
      nativeBuildInputs = [ pkgs.makeWrapper ];
      inherit installPhase;
      meta = {
        inherit description;
        mainProgram = name;
        platforms = supportedSystems;
      };
    };

  mkScriptPackage =
    {
      name,
      script,
      description,
    }:
    mkPythonCommand {
      inherit name description;
      installPhase = ''
        runHook preInstall
        mkdir -p "$out/libexec/${name}" "$out/bin"
        cp ${script} "$out/libexec/${name}/${name}.py"
        chmod +x "$out/libexec/${name}/${name}.py"
        makeWrapper ${pkgs.python3}/bin/python3 "$out/bin/${name}" \
          --add-flags "$out/libexec/${name}/${name}.py"
        runHook postInstall
      '';
    };

  mkModulePackage =
    {
      name,
      module,
      extraSources ? "",
      description,
    }:
    let
      entrypoint = builtins.replaceStrings [ "-" ] [ "_" ] name + "_main.py";
    in
    mkPythonCommand {
      inherit name description;
      installPhase = ''
        runHook preInstall
        libexec="$out/libexec/${name}"
        mkdir -p "$libexec" "$out/bin"
        cp -R ${reconcilerSource} "$libexec/reconciler"
        ${extraSources}
        chmod -R u+w "$libexec"
        cat > "$libexec/${entrypoint}" <<'PY'
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parent))

        from ${module} import main

        raise SystemExit(main())
        PY
        makeWrapper ${pkgs.python3}/bin/python3 "$out/bin/${name}" \
          --add-flags "-I" \
          --add-flags "$libexec/${entrypoint}"
        runHook postInstall
      '';
    };

  t3-runtime = runtimeLib.mkT3Runtime {
    inherit pkgs;
    release = ../releases/upstream.json;
  };
in
{
  inherit t3-runtime;
  default = t3-runtime;

  t3-bump = mkScriptPackage {
    name = "t3-bump";
    script = ../scripts/t3_bump.py;
    description = "Update pinned T3 Code release metadata from GitHub Releases";
  };

  t3-oracle = mkScriptPackage {
    name = "t3-oracle";
    script = ../scripts/t3_oracle.py;
    description = "Build-time introspection, validation, and compilation oracle for iced-t3 manifests";
  };

  t3-reconcile = mkModulePackage {
    name = "t3-reconcile";
    module = "reconciler.cli";
    description = "Crash-safe reconciler applying compiled iced-t3 manifests to writable T3 profile files";
  };

  iced-t3 = mkModulePackage {
    name = "iced-t3";
    module = "cli.main";
    extraSources = ''
      mkdir -p "$libexec/scripts"
      cp -R ${cliSource} "$libexec/cli"
      cp ${../scripts/t3_oracle.py} "$libexec/scripts/t3_oracle.py"
      touch "$libexec/scripts/__init__.py"
    '';
    description = "Unified CLI for inspecting, freezing, diffing, and adopting iced-t3 profiles";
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
