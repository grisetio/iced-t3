# T3 runtime pinning and binary feature checks.
#
#   runtime = import ./lib/runtime.nix;
#   t3 = runtime.mkT3Runtime { inherit pkgs; release = ../releases/upstream.json; };
#   check = runtime.checkRuntimeFeatures {
#     inherit pkgs;
#     runtime = t3;
#     requiredFeatures = [ "managedPolicy" { name = "custom"; markers = [ "someMarker" ]; } ];
#   };
#
# Plain attrset: every function takes `pkgs` explicitly, so importing this file
# needs no arguments.
let
  # Byte strings whose presence in a T3 runtime proves a feature exists.
  # Fork-only markers are verified ABSENT from stock pingdotgg/t3code v0.1.16.
  defaultFeatureMarkers = {
    # Stock T3 Code.
    managedPolicy = [ "ManagedPolicyFileError" ];
    providerInstances = [ "providerInstances" ];
    mcpServers = [ "mcpServers" ];
    keybindings = [ "keybindings.json" ];
    themes = [ "t3-chat-dark" ];

    # Fork-only.
    # Verified present in grisetio/t3code v0.1.16-fork.42. Option and type
    # names are minified away in the SEA bundle, so the markers are the
    # environment variables, socket names, and settings keys that survive.
    environmentTags = [ "environmentTags" ];
    sensitiveProviderInstances = [ "T3CODE_SENSITIVE_PROVIDER_INSTANCES" ];
    selfTextGeneration = [ "T3CODE_SELF_TEXT_GENERATION_PROVIDER_INSTANCES" ];
    # Not bare "elevation": that string appears in SVG attributes of stock builds.
    elevation = [
      "elevation.sock"
      "t3-elevation"
    ];
  };

  # Features every stock runtime built by mkT3Runtime advertises (and verifies).
  stockFeatures = [
    "managedPolicy"
    "providerInstances"
    "mcpServers"
    "keybindings"
    "themes"
  ];

  # Path to the T3 executable of any package: mkT3Runtime outputs, external
  # packages such as numtide/llm-agents.nix `t3code`, or custom forks.
  resolveT3Binary =
    runtime:
    if runtime ? passthru.binary then
      runtime.passthru.binary
    else if runtime ? meta.mainProgram then
      "${runtime}/bin/${runtime.meta.mainProgram}"
    else
      "${runtime}/bin/t3";

  isNonEmptyStringList =
    xs: builtins.isList xs && xs != [ ] && builtins.all (x: builtins.isString x && x != "") xs;

  # Feature entry (name string or { name; markers; }) -> { name; markers; }.
  normalizeFeature =
    featureMarkers: feature:
    if builtins.isString feature then
      if featureMarkers ? ${feature} then
        if isNonEmptyStringList featureMarkers.${feature} then
          {
            name = feature;
            markers = featureMarkers.${feature};
          }
        else
          throw "iced-t3: feature marker list for '${feature}' must be a non-empty list of non-empty strings"
      else
        throw (
          "iced-t3: unknown T3 runtime feature '${feature}'. Known features: "
          + builtins.concatStringsSep ", " (builtins.attrNames featureMarkers)
          + ". Pass { name = \"...\"; markers = [ \"...\" ]; } to check custom markers."
        )
    else if builtins.isAttrs feature && feature ? name && feature ? markers then
      if !(builtins.isString feature.name && feature.name != "") then
        throw "iced-t3: feature entry 'name' must be a non-empty string"
      else if !(isNonEmptyStringList feature.markers) then
        throw "iced-t3: feature '${feature.name}' must have 'markers' as a non-empty list of non-empty strings"
      else
        { inherit (feature) name markers; }
    else
      throw "iced-t3: each required feature must be a feature name string or { name = \"...\"; markers = [ \"...\" ]; }, got ${builtins.typeOf feature}";

  uniqueList = builtins.foldl' (acc: x: if builtins.elem x acc then acc else acc ++ [ x ]) [ ];

  # Release pin: attrset, or path to JSON in the releases/upstream.json format.
  loadRelease =
    release:
    let
      pin =
        if builtins.isAttrs release then
          release
        else if builtins.isPath release || builtins.isString release then
          builtins.fromJSON (builtins.readFile release)
        else
          throw "iced-t3: mkT3Runtime 'release' must be a path to a release JSON file or an attrset, got ${builtins.typeOf release}";
      missing = builtins.filter (k: !(pin ? ${k})) [
        "repo"
        "tag"
        "version"
        "platforms"
      ];
    in
    if missing != [ ] then
      throw "iced-t3: release pin is missing required field(s): ${builtins.concatStringsSep ", " missing}"
    else if !(builtins.isAttrs pin.platforms) || pin.platforms == { } then
      throw "iced-t3: release pin 'platforms' must be a non-empty attrset keyed by Nix system"
    else
      pin;

  selectPlatform =
    pin: system:
    let
      platform =
        pin.platforms.${system} or (throw (
          "iced-t3: T3 ${pin.repo} ${pin.tag} has no pinned runtime for system '${system}'. Supported systems: "
          + builtins.concatStringsSep ", " (builtins.attrNames pin.platforms)
        ));
      missing = builtins.filter (k: !(platform ? ${k})) [
        "url"
        "hash"
        "sha256"
      ];
    in
    if missing != [ ] then
      throw "iced-t3: release pin for ${system} is missing field(s): ${builtins.concatStringsSep ", " missing}"
    else
      platform;

  # Streams files in chunks with overlap, so markers crossing a chunk boundary
  # are found and a 160 MiB SEA binary is scanned in constant memory.
  featureScannerSource = ''
    import argparse
    import json
    import os
    import sys

    CHUNK_SIZE = 1 << 20
    SMALL_EXECUTABLE_BYTES = 1 << 20
    EXECUTABLE_NAMES = ("t3", "t3code")


    def fail(lines):
        sys.stderr.write("\n".join(lines) + "\n")
        sys.exit(1)


    def load_features(path):
        with open(path, encoding="utf-8") as handle:
            features = json.load(handle)
        if not isinstance(features, list):
            fail(["t3 feature check: features file must hold a JSON list"])
        for feature in features:
            name = feature.get("name") if isinstance(feature, dict) else None
            markers = feature.get("markers") if isinstance(feature, dict) else None
            if not isinstance(name, str) or not name:
                fail(["t3 feature check: feature without a non-empty name: %r" % (feature,)])
            if not isinstance(markers, list) or not markers or not all(isinstance(m, str) and m for m in markers):
                fail(["t3 feature check: feature %r needs a non-empty list of non-empty marker strings" % name])
        return features


    def store_root(path, store_dir):
        prefix = store_dir.rstrip("/") + "/"
        if not path.startswith(prefix):
            return None
        name = path[len(prefix):].split("/", 1)[0]
        return prefix + name if name else None


    def iter_files(root, visited_dirs):
        # Follows directory symlinks (symlinkJoin-style wrapper packages link
        # whole trees), visiting each real directory once to stay cycle-free.
        if os.path.isfile(root):
            yield root
            return
        for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
            real = os.path.realpath(dirpath)
            if real in visited_dirs:
                dirnames[:] = []
                continue
            visited_dirs.add(real)
            dirnames.sort()
            for filename in sorted(filenames):
                path = os.path.join(dirpath, filename)
                if os.path.isfile(path):
                    yield path


    def scan_file(path, remaining, found):
        longest = max(len(marker) for marker in remaining)
        tail = b""
        with open(path, "rb") as handle:
            while remaining:
                chunk = handle.read(CHUNK_SIZE)
                if not chunk:
                    return
                window = tail + chunk
                for marker in [m for m in remaining if m in window]:
                    found[marker] = path
                    del remaining[marker]
                if not remaining:
                    return
                longest = max(len(marker) for marker in remaining)
                tail = window[-(longest - 1):] if longest > 1 else b""


    def main():
        parser = argparse.ArgumentParser(prog="t3-feature-check")
        parser.add_argument("--features", required=True)
        parser.add_argument("--package", action="append", default=[])
        parser.add_argument("--executable", action="append", default=[])
        parser.add_argument("--store-dir", default="/nix/store")
        parser.add_argument("--report", required=True)
        args = parser.parse_args()

        features = load_features(args.features)

        candidates = list(args.executable)
        for package in args.package:
            candidates.extend(os.path.join(package, "bin", name) for name in EXECUTABLE_NAMES)
        executables = []
        seen = set()
        for candidate in candidates:
            if not os.path.isfile(candidate):
                continue
            resolved = os.path.realpath(candidate)
            if resolved in seen:
                continue
            seen.add(resolved)
            executables.append({"path": candidate, "resolved": resolved, "size": os.path.getsize(resolved)})
        if not executables:
            fail(["t3 feature check FAILED: no T3 executable found. Tried:"] + ["  " + c for c in candidates])

        roots = [e["resolved"] for e in executables]
        if any(e["size"] < SMALL_EXECUTABLE_BYTES for e in executables):
            # A wrapper: the program lives beside it in the package tree.
            package_roots = list(args.package)
            for e in executables:
                for path in (e["path"], e["resolved"]):
                    root = store_root(path, args.store_dir)
                    if root is not None:
                        package_roots.append(root)
            for package in package_roots:
                for sub in ("libexec", "lib"):
                    directory = os.path.join(package, sub)
                    if os.path.isdir(directory) and directory not in roots:
                        roots.append(directory)

        remaining = {}
        for feature in features:
            for marker in feature["markers"]:
                remaining[marker.encode("utf-8")] = True
        found = {}
        scanned = set()
        visited_dirs = set()
        for root in roots:
            if not remaining:
                break
            for path in iter_files(root, visited_dirs):
                if not remaining:
                    break
                resolved = os.path.realpath(path)
                if resolved in scanned:
                    continue
                scanned.add(resolved)
                scan_file(resolved, remaining, found)

        missing = []
        for feature in features:
            absent = [m for m in feature["markers"] if m.encode("utf-8") not in found]
            if absent:
                missing.append((feature["name"], absent))

        inspected = ["inspected executables:"]
        inspected += ["  %s -> %s (%d bytes)" % (e["path"], e["resolved"], e["size"]) for e in executables]
        inspected += ["inspected roots:"] + ["  " + r for r in roots]
        inspected += ["files scanned: %d" % len(scanned)]
        if missing:
            lines = ["t3 feature check FAILED: %d of %d required feature(s) missing" % (len(missing), len(features))]
            for name, absent in missing:
                lines.append("  - %s: missing marker(s) %s" % (name, ", ".join(json.dumps(m) for m in absent)))
            fail(lines + inspected)

        report = {
            "schemaVersion": 1,
            "executables": executables,
            "inspectedRoots": roots,
            "filesScanned": len(scanned),
            "features": [
                {
                    "name": feature["name"],
                    "markers": [
                        {"marker": m, "foundIn": found[m.encode("utf-8")]} for m in feature["markers"]
                    ],
                }
                for feature in features
            ],
        }
        with open(args.report, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, sort_keys=True)
            handle.write("\n")
        print("t3 feature check passed: " + ", ".join(f["name"] for f in features))
        print("\n".join(inspected))


    main()
  '';

  featureScanner = pkgs: pkgs.writeText "t3-feature-scanner.py" featureScannerSource;

  featuresJSON =
    pkgs: name: features:
    pkgs.writeText name (builtins.toJSON features);

  mkT3Runtime =
    {
      pkgs,
      release,
      extraFeatures ? [ ],
      featureMarkers ? defaultFeatureMarkers,
    }:
    let
      inherit (pkgs) lib stdenv;
      pin = loadRelease release;
      platform = selectPlatform pin stdenv.hostPlatform.system;
      extra = map (normalizeFeature featureMarkers) extraFeatures;
      # Every advertised feature is verified against the installed runtime.
      verifiedFeatures = uniqueList (map (normalizeFeature featureMarkers) stockFeatures ++ extra);
      features = uniqueList (stockFeatures ++ map (f: f.name) extra);
      source = {
        inherit (pin) repo tag;
        inherit (platform) url sha256 hash;
      };
    in
    pkgs.stdenvNoCC.mkDerivation (finalAttrs: {
      pname = "t3";
      inherit (pin) version;

      src = pkgs.fetchurl { inherit (platform) url hash; };

      nativeBuildInputs = lib.optionals stdenv.hostPlatform.isLinux [ pkgs.autoPatchelfHook ];
      buildInputs = lib.optionals stdenv.hostPlatform.isLinux [
        stdenv.cc.cc.lib
        pkgs.zlib
        pkgs.vulkan-loader
      ];

      dontConfigure = true;
      dontBuild = true;
      dontStrip = true;
      # Darwin: fixup would rewrite the Mach-O binary and invalidate both its
      # hardened-runtime code signature and the injected NODE_SEA segment.
      dontFixup = stdenv.hostPlatform.isDarwin;
      # Linux fixup only needs autoPatchelf. patchShebangs would rewrite bundled
      # node_modules scripts (e.g. koffi/cnoke.cjs) to a node that is not in the
      # closure; the self-contained SEA runtime never executes them via PATH.
      dontPatchShebangs = true;

      installPhase = ''
        runHook preInstall

        mkdir -p "$out/libexec/t3" "$out/bin"
        cp -R ./. "$out/libexec/t3/"
        chmod +x "$out/libexec/t3/t3"
        ln -s ../libexec/t3/t3 "$out/bin/t3"
      ''
      + lib.optionalString stdenv.hostPlatform.isLinux ''
        # musl prebuilds (e.g. ffi-rs-linux-x64-musl, koffi musl_x64) cannot load
        # on glibc and would leave autoPatchelf with unsatisfiable libc.musl deps.
        if [ -d "$out/libexec/t3/node_modules" ]; then
          find "$out/libexec/t3/node_modules" -type d -name '*musl*' -prune -exec rm -rf {} +
        fi
      ''
      + ''

        runHook postInstall
      '';

      preFixup = lib.optionalString stdenv.hostPlatform.isLinux ''
        for dir in "$out/libexec/t3/lib" "$out/libexec/t3/node_modules"; do
          if [ -d "$dir" ]; then
            addAutoPatchelfSearchPath "$dir"
          fi
        done
      '';

      doInstallCheck = true;
      nativeInstallCheckInputs = [ pkgs.python3 ];
      installCheckPhase = ''
        runHook preInstallCheck

        tmpdir="$(mktemp -d)"
        version_output="$(env -i HOME="$tmpdir" PATH="/usr/bin:/bin" "$out/bin/t3" --version)"
        echo "t3 --version: $version_output"
        case "$version_output" in
          *${lib.escapeShellArg finalAttrs.version}*) ;;
          *)
            echo "t3 --version did not report expected version ${finalAttrs.version}" >&2
            exit 1
            ;;
        esac

        python3 ${featureScanner pkgs} \
          --features ${featuresJSON pkgs "t3-${pin.version}-features.json" verifiedFeatures} \
          --package "$out" \
          --store-dir ${lib.escapeShellArg builtins.storeDir} \
          --report "$tmpdir/t3-feature-report.json"
        rm -rf "$tmpdir"

        runHook postInstallCheck
      '';

      passthru = {
        inherit source features;
        inherit (pin) version;
        binary = "${finalAttrs.finalPackage}/bin/t3";
      };

      meta = {
        description = "T3 Code server runtime (${pin.repo} ${pin.tag}, prebuilt)";
        homepage = "https://github.com/${pin.repo}";
        changelog = "https://github.com/${pin.repo}/releases/tag/${pin.tag}";
        license = lib.licenses.mit;
        sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
        mainProgram = "t3";
        platforms = builtins.attrNames pin.platforms;
      };
    });

  checkRuntimeFeatures =
    {
      pkgs,
      runtime,
      requiredFeatures,
      featureMarkers ? defaultFeatureMarkers,
    }:
    let
      inherit (pkgs) lib;
      features = uniqueList (map (normalizeFeature featureMarkers) requiredFeatures);
      unwrapped = runtime.unwrapped or (runtime.passthru.unwrapped or null);
      packages = [ runtime ] ++ lib.optional (unwrapped != null) unwrapped;
      executables = uniqueList (
        builtins.concatMap (p: [
          (resolveT3Binary p)
          "${p}/bin/t3"
          "${p}/bin/t3code"
        ]) packages
      );
    in
    if features == [ ] then
      throw "iced-t3: checkRuntimeFeatures needs at least one required feature"
    else
      pkgs.runCommand "t3-feature-check"
        {
          nativeBuildInputs = [ pkgs.python3 ];
          preferLocalBuild = true;
        }
        ''
          python3 ${featureScanner pkgs} \
            --features ${featuresJSON pkgs "t3-required-features.json" features} \
            --store-dir ${lib.escapeShellArg builtins.storeDir} \
            ${lib.concatMapStringsSep " " (p: "--package ${lib.escapeShellArg "${p}"}") packages} \
            ${lib.concatMapStringsSep " " (e: "--executable ${lib.escapeShellArg e}") executables} \
            --report "$out"
        '';
in
{
  inherit
    defaultFeatureMarkers
    resolveT3Binary
    featureScanner
    mkT3Runtime
    checkRuntimeFeatures
    ;
}
