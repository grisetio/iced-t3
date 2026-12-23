let
  requireFields =
    context: fields: value:
    let
      missing = builtins.filter (field: !(value ? ${field})) fields;
    in
    if missing == [ ] then
      value
    else
      throw "iced-t3: ${context} is missing required field(s): ${builtins.concatStringsSep ", " missing}";

  loadRelease =
    release:
    requireFields "Blood release pin" [ "platforms" "repo" "source" "tag" "version" ] (
      if builtins.isAttrs release then release else builtins.fromJSON (builtins.readFile release)
    );

  selectPlatform =
    pin: system:
    requireFields "Blood release pin for ${system}" [ "hash" "sha256" "url" ] (
      pin.platforms.${system} or (throw (
        "iced-t3: Blood ${pin.tag} has no pinned toolchain for system '${system}'. Supported systems: "
        + builtins.concatStringsSep ", " (builtins.attrNames pin.platforms)
      ))
    );

  mkRpathRecordingLld =
    pkgs:
    pkgs.symlinkJoin {
      name = "blood-lld-${pkgs.lld.version}";
      paths = [ pkgs.lld ];
      postBuild = pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isLinux ''
        ln -sf ${pkgs.wrapBintoolsWith { bintools = pkgs.lld; }}/bin/ld.lld "$out/bin/ld.lld"
      '';
    };

  mkBloodToolchain =
    {
      pkgs,
      release ? ../releases/blood.json,
    }:
    let
      inherit (pkgs) lib;
      inherit (pkgs.stdenvNoCC.hostPlatform) isLinux system;
      pin = loadRelease release;
      platform = selectPlatform pin system;
      stdSources = pkgs.fetchzip {
        inherit (pin.source) url;
        hash = pin.source.narHash;
      };
      compilerPath = lib.makeBinPath [
        (mkRpathRecordingLld pkgs)
        pkgs.clang
      ];
      source = {
        inherit (pin) repo tag;
        inherit (platform) url sha256 hash;
      };
    in
    pkgs.stdenvNoCC.mkDerivation (finalAttrs: {
      pname = "blood";
      inherit (pin) version;

      src = pkgs.fetchurl { inherit (platform) url hash; };

      nativeBuildInputs = [ pkgs.makeWrapper ] ++ lib.optionals isLinux [ pkgs.autoPatchelfHook ];

      dontUnpack = true;
      dontConfigure = true;
      dontBuild = true;
      dontFixup = true;

      installPhase = ''
        runHook preInstall

        libexec="$out/libexec/blood"
        mkdir -p "$libexec" "$out/bin"
        tar -xzf "$src" -C "$libexec" --no-same-owner ${lib.optionalString isLinux "--exclude=std-store"}
      ''
      + lib.optionalString isLinux ''
        autoPatchelf "$libexec/blood" "$libexec/blood-dev"

        mkdir -p "$TMPDIR/seal"
        (
          cd ${stdSources}
          PATH="$PATH:${compilerPath}" HOME="$TMPDIR/seal" \
            BLOOD_CC=clang BLOOD_OBJ_CACHE=0 BLOOD_STD_STORE=0 BLOOD_TOOLCHAIN=local \
            "$libexec/blood" build --std-store "$libexec/std-store"
        )
      ''
      + ''
        test -s "$libexec/std-store/sysroot.k2"

        makeWrapper "$libexec/blood" "$out/bin/blood" \
          --set-default BLOOD_CC clang \
          --set-default BLOOD_TOOLCHAIN local \
          --suffix PATH : ${compilerPath}

        runHook postInstall
      '';

      doInstallCheck = true;
      installCheckPhase = ''
        runHook preInstallCheck

        export HOME="$TMPDIR/install-check"
        mkdir -p "$HOME"
        version_output="$("$out/bin/blood" --version)"
        echo "blood --version: $version_output"
        case "$version_output" in
          "blood ${finalAttrs.version} "*) ;;
          *)
            echo "blood --version did not report expected version ${finalAttrs.version}" >&2
            exit 1
            ;;
        esac
        (
          cd "$HOME"
          "$out/bin/blood" new smoke
          cd smoke
          "$out/bin/blood" test
        )

        runHook postInstallCheck
      '';

      passthru = {
        inherit source;
        inherit (pin) version;
        stdStore = "${finalAttrs.finalPackage}/libexec/blood/std-store";
      };

      meta = {
        description = "Blood compiler and tools (${pin.repo} ${pin.tag}, prebuilt)";
        homepage = "https://github.com/${pin.repo}";
        changelog = "https://github.com/${pin.repo}/releases/tag/${pin.tag}";
        license = lib.licenses.mit;
        sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
        mainProgram = "blood";
        platforms = builtins.attrNames pin.platforms;
      };
    });

  mkBloodPackage =
    {
      pkgs,
      pname,
      version,
      src,
      entry,
      binName ? pname,
      bloodToolchain ? mkBloodToolchain { inherit pkgs; },
      extraBuildInputs ? [ ],
      extraNativeBuildInputs ? [ ],
      extraLinkFlags ? [ ],
      doCheck ? true,
      meta ? { },
    }:
    let
      inherit (pkgs) lib;
    in
    pkgs.clangStdenv.mkDerivation {
      inherit
        pname
        version
        src
        doCheck
        ;

      strictDeps = true;
      nativeBuildInputs = [
        bloodToolchain
        (mkRpathRecordingLld pkgs)
      ]
      ++ extraNativeBuildInputs;
      buildInputs = extraBuildInputs;

      env = {
        BLOOD_CC = "clang";
        BLOOD_CPU = "generic";
        BLOOD_OFFLINE = "1";
        BLOOD_STD_STORE = "${bloodToolchain}/libexec/blood/std-store";
        BLOOD_TOOLCHAIN = "local";
        NIX_LDFLAGS = toString extraLinkFlags;
      };

      configurePhase = ''
        runHook preConfigure
        export HOME="$TMPDIR" BLOOD_JOBS="$NIX_BUILD_CORES"
        runHook postConfigure
      '';

      buildPhase = ''
        runHook preBuild
        mkdir -p "$out/bin"
        blood --db "$TMPDIR/blood-db" build ${lib.escapeShellArg entry} --release -o "$out/bin/"${lib.escapeShellArg binName}
        runHook postBuild
      '';

      checkPhase = ''
        runHook preCheck
        blood --db "$TMPDIR/blood-db" check
        blood --db "$TMPDIR/blood-db" lint
        blood --db "$TMPDIR/blood-db" test
        runHook postCheck
      '';

      installPhase = ''
        runHook preInstall
        test -x "$out/bin/"${lib.escapeShellArg binName}
        runHook postInstall
      '';

      meta = {
        mainProgram = binName;
        inherit (bloodToolchain.meta) platforms;
      }
      // meta;
    };
in
{
  inherit mkBloodToolchain mkBloodPackage;
}
