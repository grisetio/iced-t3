{
  self,
  pkgs,
  system,
  nixpkgs,
  home-manager,
  runtimeLib,
  oracleLib,
}:
let
  runtime = self.packages.${system}.t3-runtime;
  t3Oracle = self.packages.${system}.t3-oracle;
  icedT3Pkg = self.packages.${system}.iced-t3;
  reconcilePkg = self.packages.${system}.t3-reconcile;
  bumpPkg = self.packages.${system}.t3-bump;
  introspection = oracleLib.introspectRuntime { inherit pkgs runtime; };
  minimalCompiled = oracleLib.compileManifest {
    inherit pkgs runtime introspection;
    manifest = ../manifest/examples/minimal-raw.json;
  };
  fullCompiled = oracleLib.compileManifest {
    inherit pkgs runtime introspection;
    manifest = ../manifest/examples/full-raw.json;
  };
  fullValidated = oracleLib.validateManifest {
    inherit pkgs runtime introspection;
    manifest = ../manifest/examples/full-raw.json;
    requiredFeatures = [
      "managedPolicy"
      "providerInstances"
      "mcpServers"
      "keybindings"
      "themes"
    ];
  };
  stockFeaturesCheck = runtimeLib.checkRuntimeFeatures {
    inherit pkgs runtime;
    requiredFeatures = [
      "managedPolicy"
      "providerInstances"
      "mcpServers"
      "keybindings"
      "themes"
      {
        name = "customPolicySymbol";
        markers = [ "ManagedPolicyFileError" ];
      }
    ];
  };
  t3Bin = runtimeLib.resolveT3Binary runtime;

  runtimeClosure = pkgs.closureInfo {
    rootPaths = [
      icedT3Pkg
      reconcilePkg
    ];
  };

  moduleHelpers = import ./modules/helpers.nix {
    inherit self home-manager;
    inherit (pkgs) lib;
  };
  v2SampleHome = moduleHelpers.mkHome pkgs [
    {
      programs.t3 = {
        enable = true;
        reconcilerPackage = pkgs.writeShellScriptBin "t3-reconcile" "exit 0";
        desktop = {
          enable = true;
          customFrontend.directory = "/opt/t3-frontend";
        };
        themes.nord-frost = {
          source = ./modules/fixtures/nord-frost.json;
          cssFile = ./fixtures/theme-extra.css;
          background = ./fixtures/theme-bg.png;
        };
        defaultTheme = "nord-frost";
        defaultAppearance = "dark";
        defaultSidebarRowLayout = {
          top = [
            "projectIcon"
            "projectName"
            "spacer"
            "time"
          ];
          middle = [ "title" ];
          bottom = [ "agents" ];
          hidden = [ ];
        };
        desktopSettings.default.updateChannel = "latest";
        clientSettings.default.timestampFormat = "24-hour";
      };
    }
  ];
  v2SampleRawManifest = pkgs.writeText "iced-t3-v2-sample-raw.json" (
    builtins.toJSON v2SampleHome.programs.t3.rawManifest
  );
in
{
  packages = pkgs.linkFarm "iced-t3-packages" self.packages.${system};

  closure-purity =
    pkgs.runCommand "iced-t3-closure-purity"
      {
        inherit
          icedT3Pkg
          reconcilePkg
          t3Oracle
          bumpPkg
          runtimeClosure
          ;
      }
      ''
        for bin in \
          "$icedT3Pkg/bin/iced-t3" \
          "$reconcilePkg/bin/t3-reconcile" \
          "$t3Oracle/bin/t3-oracle" \
          "$bumpPkg/bin/t3-bump"; do
          test -x "$bin"
        done

        if grep -Eiq '(^|[-/])(python[0-9.]*|nodejs[-a-z0-9.]*)([-._0-9]|$)' "$runtimeClosure/store-paths"; then
          echo "iced-t3 closure purity FAILED: found forbidden Python or Node reference in runtime closure:" >&2
          grep -Ei '(^|[-/])(python[0-9.]*|nodejs[-a-z0-9.]*)([-._0-9]|$)' "$runtimeClosure/store-paths" >&2
          exit 1
        fi

        env -i PATH=/nonexistent "$icedT3Pkg/bin/iced-t3" --help > iced-help.txt
        test -s iced-help.txt
        env -i PATH=/nonexistent "$reconcilePkg/bin/t3-reconcile" --help > reconcile-help.txt
        test -s reconcile-help.txt

        cp "$runtimeClosure/store-paths" "$out"
      '';

  codec-differential =
    pkgs.runCommand "iced-t3-codec-differential"
      {
        nativeBuildInputs = [ pkgs.nodejs-slim_26 ];
        codecPath = ../releases/upstream.codec.mjs;
        factsPath = ../releases/upstream.facts.json;
      }
      ''
        node - <<'JS'
        const { spawnSync } = require("node:child_process");
        const fs = require("node:fs");

        const codecPath = process.env.codecPath;
        const facts = JSON.parse(fs.readFileSync(process.env.factsPath, "utf8"));

        function runCodec(args, input) {
          const res = spawnSync(process.execPath, [codecPath, ...args], {
            input: input === undefined ? undefined : JSON.stringify(input),
            encoding: "utf8",
          });
          if (res.error) throw res.error;
          const parsed = JSON.parse(res.stdout);
          return { status: res.status, body: parsed, stderr: res.stderr };
        }

        function assert(cond, msg) {
          if (!cond) {
            console.error("FAIL:", msg);
            process.exit(1);
          }
        }

        const ver = runCodec(["version"]);
        assert(ver.status === 0, "version must exit 0");
        assert(ver.body.schemaVersion === 1, "codec schemaVersion must be 1");
        assert(
          ver.body.runtimeVersion === facts.runtimeVersion,
          "codec runtimeVersion " + ver.body.runtimeVersion + " != facts " + facts.runtimeVersion
        );
        assert(
          ver.body.sourceCommit === facts.sourceCommit,
          "codec sourceCommit " + ver.body.sourceCommit + " != facts " + facts.sourceCommit
        );

        const cases = [
          { name: "client diffLayout unified rejected", args: ["validate-client", "--strict"], input: { diffLayout: "unified" }, expectOk: false },
          { name: "client glassOpacity 39 rejected", args: ["validate-client", "--strict"], input: { glassOpacity: 39 }, expectOk: false },
          { name: "client glassOpacity null rejected", args: ["validate-client", "--strict"], input: { glassOpacity: null }, expectOk: false },
          { name: "client confirmQuit true accepted", args: ["validate-client", "--strict"], input: { confirmQuit: true }, expectOk: true },
          { name: "client appearanceContrast 201 rejected", args: ["validate-client", "--strict"], input: { appearanceContrast: 201 }, expectOk: false },
          { name: "client valid subset accepted", args: ["validate-client", "--strict"], input: { diffLayout: "split", glassOpacity: 80, appearanceContrast: 100 }, expectOk: true },
          { name: "client unknown key rejected in strict mode", args: ["validate-client", "--strict"], input: { __iced_t3_unknown_client_key__: true }, expectOk: false },
          { name: "desktop updateChannel accepted", args: ["validate-desktop", "--strict"], input: { updateChannel: "latest" }, expectOk: true },
          { name: "desktop confirmQuit rejected", args: ["validate-desktop", "--strict"], input: { confirmQuit: "hold" }, expectOk: false },
          { name: "theme css @import rejected", args: ["validate-theme-css"], input: { css: "@import url(https://evil.example/a.css);" }, expectOk: false },
          { name: "theme css image-set rejected", args: ["validate-theme-css"], input: { css: "body { background: image-set(url(https://evil.example/a.png) 1x); }" }, expectOk: false },
          { name: "theme css local selector accepted", args: ["validate-theme-css"], input: { css: "[data-slot=\"sidebar\"] { opacity: 0.95; }" }, expectOk: true },
          { name: "sidebar empty object accepted", args: ["validate-sidebar-layout"], input: {}, expectOk: true },
          { name: "sidebar invalid item rejected", args: ["validate-sidebar-layout"], input: { top: ["nonexistentItem"] }, expectOk: false },
          { name: "keybindings multi-chord rejected", args: ["validate-keybindings", "--strict"], input: [{ key: "mod+k mod+j", command: "commandPalette.toggle" }], expectOk: false },
          { name: "keybindings bare modifier rejected", args: ["validate-keybindings", "--strict"], input: [{ key: "ctrl+", command: "commandPalette.toggle" }], expectOk: false },
          { name: "keybindings valid single chord accepted", args: ["validate-keybindings", "--strict"], input: [{ key: "mod+k", command: "commandPalette.toggle" }], expectOk: true },
        ];

        for (const c of cases) {
          const res = runCodec(c.args, c.input);
          assert(
            res.body.ok === c.expectOk && (res.status === 0) === c.expectOk,
            c.name + ": expected ok=" + c.expectOk + ", got status=" + res.status + " body=" + JSON.stringify(res.body)
          );
        }

        const batchOk = runCodec(["batch", "--strict"], [
          { kind: "validate-client", payload: { confirmQuit: true } },
          { kind: "validate-desktop", payload: { updateChannel: "latest" } },
          { kind: "validate-theme-css", payload: { css: "[data-slot=\"sidebar\"] { opacity: 0.9; }" } },
          { kind: "validate-sidebar-layout", payload: {} },
          { kind: "validate-keybindings", payload: [{ key: "mod+k", command: "commandPalette.toggle" }] },
        ]);
        assert(
          batchOk.status === 0 && batchOk.body.ok === true && batchOk.body.results.length === 5 && batchOk.body.results.every((r) => r.ok === true),
          "batch positive failed: " + JSON.stringify(batchOk)
        );

        const batchMixed = runCodec(["batch", "--strict"], [
          { kind: "validate-client", payload: { confirmQuit: true } },
          { kind: "validate-client", payload: { diffLayout: "unified" } },
          { kind: "validate-theme-css", payload: { css: "@import url(https://evil.example/a.css);" } },
        ]);
        assert(
          batchMixed.status === 1
            && batchMixed.body.ok === false
            && batchMixed.body.results.length === 3
            && batchMixed.body.results[0].ok === true
            && batchMixed.body.results[1].ok === false
            && batchMixed.body.results[2].ok === false,
          "batch mixed failed: " + JSON.stringify(batchMixed)
        );

        console.log("PASS codec-differential: " + cases.length + " cases + 2 batch checks");
        JS
        touch "$out"
      '';

  manifest-schema =
    pkgs.runCommand "iced-t3-manifest-schema"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        inherit v2SampleRawManifest;
      }
      ''
        cp -R ${self} ./src
        chmod -R u+w ./src
        cd ./src
        python3 - <<'PY'
        import copy, json, os, sys
        sys.path.insert(0, "tests")
        from test_manifest_schema import Draft202012Validator

        schema = json.loads(open("manifest/schema.json", encoding="utf-8").read())
        compiled_validator = Draft202012Validator(schema)
        raw_v1_validator = Draft202012Validator({
            "$defs": schema["$defs"],
            "$ref": "#/$defs/rawManifest",
        })
        raw_v2_validator = Draft202012Validator({
            "$defs": schema["$defs"],
            "$ref": "#/$defs/rawManifestV2",
        })

        for path in ("manifest/examples/minimal-raw.json", "manifest/examples/full-raw.json"):
            doc = json.loads(open(path, encoding="utf-8").read())
            errs = raw_v1_validator.validate(doc)
            assert not errs, f"{path} failed rawManifest schema: {errs}"

        for path in ("manifest/examples/minimal-compiled.json", "manifest/examples/full-compiled.json"):
            doc = json.loads(open(path, encoding="utf-8").read())
            errs = compiled_validator.validate(doc)
            assert not errs, f"{path} failed compiled schema: {errs}"

        v2_raw = json.loads(open(os.environ["v2SampleRawManifest"], encoding="utf-8").read())
        assert v2_raw["schemaVersion"] == 2
        errs = raw_v2_validator.validate(v2_raw)
        assert not errs, f"v2 sample raw manifest failed rawManifestV2 schema: {errs}"

        bad_coupled = copy.deepcopy(v2_raw)
        bad_coupled["operations"] = [
            {
                "id": "server.badCoupled",
                "target": "serverSettings",
                "path": ["defaultAppearance"],
                "mode": "default",
                "strategy": "atomic",
                "value": "dark",
                "retire": "removeKey",
                "coupledGroup": "appearance-theme",
            }
        ]
        assert raw_v2_validator.validate(bad_coupled), "expected coupledGroup without stampPath to fail schema"

        bad_migration = copy.deepcopy(v2_raw)
        bad_migration["migrations"] = [
            {
                "id": "reconcile-dense-defaults",
                "version": 2,
                "target": "clientSettings",
                "kind": "reconcileDenseDefaults",
                "params": {"target": "clientSettings"},
            }
        ]
        assert raw_v2_validator.validate(bad_migration), "expected reconcile-dense-defaults version 2 to fail schema"

        bad_bg = copy.deepcopy(v2_raw)
        bad_bg["targets"]["themes"].pop("themeBackgroundPrecedence", None)
        assert raw_v2_validator.validate(bad_bg), "expected theme background without themeBackgroundPrecedence to fail schema"

        print("PASS manifest-schema: v1 raw, v1 compiled, v2 raw, and v2 negative cases")
        PY
        touch "$out"
      '';

  oracle-fixture-v0-1-17 =
    pkgs.runCommand "iced-t3-oracle-fixture-v0-1-17"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        fixtureIntrospection = ./fixtures/introspection-v0.1.17.json;
      }
      ''
        cp -R ${self} ./src
        chmod -R u+w ./src
        cd ./src
        python3 - <<'PY'
        import json, os, sys
        sys.path.insert(0, "tests")
        from test_manifest_schema import Draft202012Validator

        ABSENT = {"__iced_t3_absent__": True}
        schema = json.loads(open("manifest/schema.json", encoding="utf-8").read())
        validator = Draft202012Validator(schema)
        intro = json.loads(open(os.environ["fixtureIntrospection"], encoding="utf-8").read())

        assert intro["schemaVersion"] == 1
        assert intro["runtimeVersion"] == "0.1.17"
        assert intro["settingCount"] == len(intro["defaults"])
        assert intro["defaults"]["automaticGitFetchInterval"] == {"hasDefault": True, "value": 30000}
        assert intro["defaults"]["storageCleanup.worktreeOnMerge"] == {"hasDefault": True, "value": False}
        assert intro["defaults"]["providerModelPreferences"] == {"hasDefault": True, "value": None}
        assert intro["defaults"]["backgroundActivity.baseProfile"] == {"hasDefault": False}

        minimal = json.loads(open("manifest/examples/minimal-compiled.json", encoding="utf-8").read())
        assert not validator.validate(minimal)
        auto_op = next(op for op in minimal["operations"] if op["path"] == ["automaticGitFetchInterval"])
        assert ABSENT in auto_op["expectedPersistedForms"] and 30000 in auto_op["expectedPersistedForms"]

        full = json.loads(open("manifest/examples/full-compiled.json", encoding="utf-8").read())
        assert not validator.validate(full)
        storage_op = next(op for op in full["operations"] if op["path"] == ["storageCleanup"])
        wm_leaf = next(u for u in storage_op["leafUnits"] if u["path"] == ["storageCleanup", "worktreeOnMerge"])
        assert ABSENT in wm_leaf["expectedPersistedForms"] and False in wm_leaf["expectedPersistedForms"]

        print("PASS oracle-fixture-v0-1-17: deterministic v0.1.17 defaults and compiled examples")
        PY
        touch "$out"
      '';

  module-tests = import ./modules {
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
      ;
  };

  formatting = pkgs.runCommand "iced-t3-formatting" { nativeBuildInputs = [ pkgs.nixfmt ]; } ''
    cd ${self}
    find . \( -name .git -o -name .work \) -prune -o -type f -name '*.nix' -exec nixfmt --check {} +
    touch "$out"
  '';

  no-comments = import ../checks/no-comments/test.nix {
    inherit pkgs;
    src = self;
  };

  deadnix = pkgs.runCommand "iced-t3-deadnix" { nativeBuildInputs = [ pkgs.deadnix ]; } ''
    deadnix --fail ${self}
    touch "$out"
  '';

  statix = pkgs.runCommand "iced-t3-statix" { nativeBuildInputs = [ pkgs.statix ]; } ''
    statix check ${self}
    touch "$out"
  '';

  workflow-lint =
    pkgs.runCommand "iced-t3-workflow-lint"
      {
        nativeBuildInputs = [
          pkgs.actionlint
          pkgs.shellcheck
          pkgs.zizmor
        ];
      }
      ''
        mkdir .git
        ln -s ${self}/.github .github
        actionlint
        zizmor --offline --no-progress ${self}/.github/workflows
        touch "$out"
      '';

  template-eval =
    let
      template = import (self.templates.default.path + "/flake.nix");
      outputs = template.outputs {
        inherit nixpkgs home-manager;
        iced-t3 = self;
        self = outputs;
      };
      homes = outputs.homeConfigurations;
      valid =
        home:
        let
          cfg = home.config.programs.t3;
        in
        cfg.enable && cfg.compiledManifest != null && builtins.isString home.activationPackage.drvPath;
    in
    assert valid homes.default;
    assert valid homes.${system};
    assert homes.${system}.activationPackage.system == system;
    assert outputs ? checks.${system}.t3;
    assert
      outputs.checks.${system}.t3.drvPath == homes.${system}.config.programs.t3.compiledManifest.drvPath;
    assert outputs.checks.${system}.t3.system == system;
    pkgs.runCommand "iced-t3-template-eval" { } ''
      touch "$out"
    '';

  schema-unittest =
    pkgs.runCommand "iced-t3-schema-unittest"
      {
        nativeBuildInputs = [ pkgs.python3 ];
      }
      ''
        cp -R ${self} ./src
        chmod -R u+w ./src
        cd ./src
        python3 -m unittest tests/test_manifest_schema.py
        touch "$out"
      '';

  reconciler-tests =
    pkgs.runCommand "iced-t3-reconciler-tests"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        T3_RECONCILE_BIN = "${reconcilePkg}/bin/t3-reconcile";
      }
      ''
        standalone="$(mktemp -d)"
        (
          cd "$standalone"
          "$T3_RECONCILE_BIN" --help > help.txt
          test -s help.txt

          "$T3_RECONCILE_BIN" apply \
            --state-dir "$standalone/full-state" \
            --manifest "${self}/manifest/examples/full-compiled.json" > apply1.txt
          "$T3_RECONCILE_BIN" diff --json \
            --state-dir "$standalone/full-state" \
            --manifest "${self}/manifest/examples/full-compiled.json" > diff1.json
          python3 - "$standalone/full-state" diff1.json <<'PY'
        import json, pathlib, sys
        state = pathlib.Path(sys.argv[1])
        diff = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
        assert diff["hasChanges"] is False, diff
        desktop = json.loads((state / "desktop-settings.json").read_text(encoding="utf-8"))
        client = json.loads((state / "client-settings.json").read_text(encoding="utf-8"))
        assert desktop == {"updateChannel": "latest"}, desktop
        assert client == {"confirmQuit": "hold", "timestampFormat": "24-hour"}, client
        PY

          ln -s /etc/hosts "$standalone/full-state/settings.json.link"
          ln -sf "$standalone/full-state/settings.json.link" "$standalone/full-state/settings.json"
          set +e
          "$T3_RECONCILE_BIN" apply \
            --state-dir "$standalone/full-state" \
            --manifest "${self}/manifest/examples/full-compiled.json" 2> sec.err
          sec_rc=$?
          set -e
          test "$sec_rc" -eq 6

          CALLER_SENTINEL="from-caller" "$T3_RECONCILE_BIN" exec \
            --state-dir "$standalone/exec-state" \
            --manifest "${self}/manifest/examples/minimal-compiled.json" \
            -- python3 -c 'import os; assert os.environ.get("CALLER_SENTINEL") == "from-caller", os.environ.get("CALLER_SENTINEL")'
        )
        touch "$out"
      '';

  cli-tests =
    pkgs.runCommand "iced-t3-cli-tests"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        ICED_T3_BIN = "${icedT3Pkg}/bin/iced-t3";
        SKILL_DIR = "${self.packages.${system}.skill}";
      }
      ''
        export HOME="$(mktemp -d)"

        python3 - "$SKILL_DIR/SKILL.md" "${self}/skills" <<'PY'
        import re, sys
        from pathlib import Path

        skill, skills_root = Path(sys.argv[1]), Path(sys.argv[2])
        text = skill.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert lines and lines[0] == "---", f"{skill}: line 1 must be ---"
        assert "---" in lines[1:], f"{skill}: frontmatter is not closed by a second ---"
        frontmatter = lines[1:lines.index("---", 1)]
        for line in frontmatter:
            assert re.match(r"[A-Za-z][A-Za-z0-9_-]*: \S", line), f"{skill}: frontmatter line is not a single-line key: {line!r}"
        fields = dict(line.split(": ", 1) for line in frontmatter)
        assert len(fields) == len(frontmatter), f"{skill}: duplicate frontmatter keys"
        name = fields.get("name")
        assert name == "iced-t3", f"{skill}: name must be iced-t3, got {name!r}"
        source = skills_root / name / "SKILL.md"
        assert source.is_file(), f"{skill}: name {name!r} does not match a directory under skills/"
        assert source.read_text(encoding="utf-8") == text, f"{skill}: packaged skill differs from {source}"
        description = fields.get("description", "")
        assert re.match(r"Use (when|to) \S", description), (
            f"{skill}: description must be one line starting with 'Use when ' or 'Use to ': {description!r}"
        )
        PY

        standalone="$(mktemp -d)"
        (
          cd "$standalone"
          "$ICED_T3_BIN" --help > help.txt
          test -s help.txt
          "$ICED_T3_BIN" settings --manifest "${self}/manifest/examples/minimal-compiled.json" > settings.txt
          test -s settings.txt
          "$ICED_T3_BIN" settings --target all --json --manifest "${self}/manifest/examples/full-compiled.json" > all.json
          "$ICED_T3_BIN" check --manifest "${self}/manifest/examples/minimal-compiled.json"
          "$ICED_T3_BIN" check --manifest "${self}/manifest/examples/full-compiled.json"
          "$ICED_T3_BIN" doctor --json --state-dir "$standalone/empty-state" --manifest "${self}/manifest/examples/full-compiled.json" > doctor.json

          mkdir -p "$standalone/dense-state"
          python3 - "${self}/releases/upstream.facts.json" "$standalone/dense-state/client-settings.json" <<'PY'
        import json, pathlib, sys
        facts = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
        dense = {k: v["default"] for k, v in facts["clientSettings"].items() if "default" in v}
        pathlib.Path(sys.argv[2]).write_text(json.dumps(dense, indent=2) + "\n", encoding="utf-8")
        PY
          "$ICED_T3_BIN" freeze --target client --format json --state-dir "$standalone/dense-state" > freeze-empty.json

          python3 - "$standalone/dense-state/client-settings.json" <<'PY'
        import json, pathlib, sys
        p = pathlib.Path(sys.argv[1])
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["timestampFormat"] = "24-hour"
        p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        PY
          "$ICED_T3_BIN" freeze --target client --format json --state-dir "$standalone/dense-state" > freeze-one.json

          python3 - all.json doctor.json freeze-empty.json freeze-one.json <<'PY'
        import json, pathlib, sys
        all_s = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
        doctor = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
        empty = json.loads(pathlib.Path(sys.argv[3]).read_text(encoding="utf-8"))
        one = json.loads(pathlib.Path(sys.argv[4]).read_text(encoding="utf-8"))
        assert len(all_s["settings"]) >= 400, len(all_s["settings"])
        assert isinstance(doctor, dict) and "ok" in doctor, doctor
        assert empty["unmanaged"] == [], empty
        assert len(one["unmanaged"]) == 1 and one["unmanaged"][0]["path"] == ["timestampFormat"], one
        PY
        )
        touch "$out"
      '';

  oracle-live-positive =
    pkgs.runCommand "iced-t3-oracle-live-positive"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        inherit
          introspection
          minimalCompiled
          fullCompiled
          fullValidated
          stockFeaturesCheck
          t3Bin
          ;
        oracleBin = "${t3Oracle}/bin/t3-oracle";
        codecPath = ../releases/upstream.codec.mjs;
        factsPath = ../releases/upstream.facts.json;
        secretRulesPath = ../data/secret-rules.json;
      }
      ''
        cp -R ${self} ./src
        chmod -R u+w ./src
        cd ./src

        python3 - <<'PY'
        import json, os, subprocess, sys, tempfile
        sys.path.insert(0, "tests")
        from test_manifest_schema import Draft202012Validator

        ABSENT = {"__iced_t3_absent__": True}
        schema = json.loads(open("manifest/schema.json", encoding="utf-8").read())
        validator = Draft202012Validator(schema)

        intro = json.loads(open(os.environ["introspection"], encoding="utf-8").read())
        defaults = intro["defaults"]
        assert intro["settingCount"] == len(defaults) and intro["settingCount"] >= 50, (
            f"unexpected settingCount: {intro['settingCount']}"
        )

        minimal_text = open(os.environ["minimalCompiled"], encoding="utf-8").read()
        minimal = json.loads(minimal_text)
        errs = validator.validate(minimal)
        assert not errs, f"minimalCompiled schema errors: {errs}"
        assert minimal_text == open("manifest/examples/minimal-compiled.json", encoding="utf-8").read(), (
            "manifest/examples/minimal-compiled.json drifted from live compileManifest output"
        )

        full_text = open(os.environ["fullCompiled"], encoding="utf-8").read()
        full = json.loads(full_text)
        errs = validator.validate(full)
        assert not errs, f"fullCompiled schema errors: {errs}"
        assert full_text == open("manifest/examples/full-compiled.json", encoding="utf-8").read(), (
            "manifest/examples/full-compiled.json drifted from live compileManifest output"
        )

        val = json.loads(open(os.environ["fullValidated"], encoding="utf-8").read())
        assert val == {"valid": True}, val

        feat = json.loads(open(os.environ["stockFeaturesCheck"], encoding="utf-8").read())
        expected_features = [
            ("managedPolicy", ["ManagedPolicyFileError"]),
            ("providerInstances", ["providerInstances"]),
            ("mcpServers", ["mcpServers"]),
            ("keybindings", ["keybindings.json"]),
            ("themes", ["t3-chat-dark"]),
            ("customPolicySymbol", ["ManagedPolicyFileError"]),
        ]
        found_features = [(f["name"], [m["marker"] for m in f["markers"]]) for f in feat["features"]]
        assert found_features == expected_features, found_features
        for feature in feat["features"]:
            for record in feature["markers"]:
                assert os.path.isfile(record["foundIn"]), (feature["name"], record)

        scalar_key = None
        scalar_val = None
        for key in sorted(defaults):
            if "." in key:
                continue
            entry = defaults[key]
            if entry.get("hasDefault") is True and isinstance(entry.get("value"), (bool, int, float, str)):
                if isinstance(entry["value"], str) and not entry["value"]:
                    continue
                scalar_key = key
                scalar_val = entry["value"]
                break
        assert scalar_key is not None, "no scalar top-level default found in introspection"

        dotted_groups = {}
        for key, entry in defaults.items():
            if key.count(".") == 1 and entry.get("hasDefault") is True:
                parent, child = key.split(".", 1)
                if parent in ("cloudSpeechCredentials", "sourceControlHosts", "textGenerationModelSelection"):
                    continue
                if isinstance(entry.get("value"), (bool, int, float, str)):
                    dotted_groups.setdefault(parent, {})[child] = entry["value"]
        leaf_parent = next((p for p, kids in sorted(dotted_groups.items()) if len(kids) >= 2), None)
        assert leaf_parent is not None, "no multi-leaf dotted setting found in introspection"
        leaf_items = dict(sorted(dotted_groups[leaf_parent].items())[:2])

        facts = json.loads(open(os.environ["factsPath"], encoding="utf-8").read())
        client_key, client_entry = next(
            (k, v)
            for k, v in sorted(facts["clientSettings"].items())
            if isinstance(v.get("default"), (bool, int, float, str)) and not v.get("deprecated")
        )
        desktop_key, desktop_entry = next(
            (k, v)
            for k, v in sorted(facts["desktopSettings"].items())
            if isinstance(v.get("default"), (bool, int, float, str)) and k != "customFrontend"
        )

        canary = {
            "schemaVersion": 2,
            "targets": {
                "serverSettings": {
                    "relativePath": "settings.json",
                    "consumer": "server",
                    "persistence": "sparse",
                    "format": "json-object",
                    "permissions": "0600",
                },
                "desktopSettings": {
                    "relativePath": "desktop-settings.json",
                    "consumer": "desktop",
                    "persistence": "sparse",
                    "format": "json-object",
                    "permissions": "0600",
                },
                "clientSettings": {
                    "relativePath": "client-settings.json",
                    "consumer": "desktop",
                    "persistence": "dense",
                    "format": "json-object",
                    "permissions": "0600",
                },
            },
            "capabilities": {
                "serverClientSettingsSync": "supported" if facts["capabilities"]["serverClientSettingsSync"] else "unsupported",
            },
            "operations": [
                {
                    "id": f"server.{scalar_key}",
                    "target": "serverSettings",
                    "path": [scalar_key],
                    "mode": "default",
                    "strategy": "atomic",
                    "value": scalar_val,
                    "retire": "removeKey",
                    "source": f"programs.t3.settings.default.{scalar_key}",
                },
                {
                    "id": f"server.{leaf_parent}",
                    "target": "serverSettings",
                    "path": [leaf_parent],
                    "mode": "default",
                    "strategy": "leaves",
                    "value": leaf_items,
                    "retire": "removeKey",
                    "source": f"programs.t3.settings.leaves.{leaf_parent}",
                },
                {
                    "id": f"client.{client_key}",
                    "target": "clientSettings",
                    "path": [client_key],
                    "mode": "default",
                    "strategy": "atomic",
                    "value": client_entry["default"],
                    "retire": "removeKey",
                    "source": f"programs.t3.clientSettings.default.{client_key}",
                },
                {
                    "id": f"desktop.{desktop_key}",
                    "target": "desktopSettings",
                    "path": [desktop_key],
                    "mode": "default",
                    "strategy": "atomic",
                    "value": desktop_entry["default"],
                    "retire": "removeKey",
                    "source": f"programs.t3.desktopSettings.default.{desktop_key}",
                },
            ],
            "themes": {},
            "migrations": [],
        }

        with tempfile.TemporaryDirectory() as td:
            raw_path = os.path.join(td, "canary-raw.json")
            out_path = os.path.join(td, "canary-compiled.json")
            open(raw_path, "w", encoding="utf-8").write(json.dumps(canary))
            res = subprocess.run(
                [
                    os.environ["oracleBin"],
                    "compile",
                    "--t3-bin", os.environ["t3Bin"],
                    "--manifest", raw_path,
                    "--schema", "manifest/schema.json",
                    "--introspection", os.environ["introspection"],
                    "--codec", os.environ["codecPath"],
                    "--facts", os.environ["factsPath"],
                    "--secret-rules", os.environ["secretRulesPath"],
                    "--output", out_path,
                ],
                text=True,
                capture_output=True,
            )
            assert res.returncode == 0, f"dynamic live canary failed:\n{res.stdout}\n{res.stderr}"
            compiled = json.loads(open(out_path, encoding="utf-8").read())
            errs = validator.validate(compiled)
            assert not errs, f"dynamic live canary compiled schema errors: {errs}"
            ops = {op["id"]: op for op in compiled["operations"]}
            assert ABSENT in ops[f"server.{scalar_key}"]["expectedPersistedForms"]
            leaf_units = ops[f"server.{leaf_parent}"]["leafUnits"]
            assert all(ABSENT in u["expectedPersistedForms"] for u in leaf_units), leaf_units
        print(f"PASS live dynamic canary: scalar={scalar_key}, leaves={leaf_parent}, client={client_key}, desktop={desktop_key}")
        PY
        touch "$out"
      '';

  oracle-live-negative =
    let
      secretOp = path: value: {
        schemaVersion = 1;
        targets.serverSettings = {
          relativePath = "settings.json";
          format = "json-object";
          permissions = "0600";
        };
        operations = [
          {
            id = "secret-test";
            target = "serverSettings";
            inherit path value;
            mode = "enforce";
            strategy = "atomic";
            retire = "none";
          }
        ];
      };
      evalRejectsSecret =
        m:
        !(builtins.tryEval (
          oracleLib.validateManifest {
            inherit pkgs runtime introspection;
            manifest = m;
          }
        )).success;
    in
    assert evalRejectsSecret (
      secretOp
        [
          "mcpServers"
          "gh"
        ]
        {
          enabled = true;
          transport = {
            type = "stdio";
            command = "npx";
            args = [ ];
            env = [
              {
                name = "TOKEN";
                value = "ghp_secret";
                sensitive = true;
              }
            ];
          };
        }
    );
    assert evalRejectsSecret (
      secretOp
        [
          "projectSettingsOverrides"
          "repo"
          "mcpServers"
          "gh"
        ]
        {
          enabled = true;
          transport = {
            type = "stdio";
            command = "npx";
            args = [
              "--api-key"
              "sk-secret"
            ];
            env = [ ];
          };
        }
    );
    assert evalRejectsSecret (
      secretOp
        [
          "mcpServers"
          "sse"
        ]
        {
          enabled = true;
          transport = {
            type = "http";
            url = "https://mcp.example.com/sse?%74oken=secret";
            headers = [ ];
          };
        }
    );
    assert evalRejectsSecret (
      secretOp
        [
          "easDeviceHosts"
        ]
        [
          {
            id = "mac";
            accessToken = "eas_secret";
          }
        ]
    );
    assert evalRejectsSecret (
      secretOp
        [
          "sourceControlHosts"
          "github"
        ]
        {
          token = "ghp_secret";
        }
    );
    assert evalRejectsSecret (
      secretOp [
        "providerInstances"
        "work"
        "config"
        "apiKey"
      ] "sk-secret"
    );
    assert evalRejectsSecret (
      secretOp [
        "sourceControlHosts"
        "github"
        "signIns"
        "github.com"
      ] "gho_session_secret"
    );
    assert evalRejectsSecret (
      secretOp [
        "providerInstances"
        "opencode"
        "config"
        "serverUrl"
      ] " https://user:pass@opencode.internal:4096"
    );
    assert evalRejectsSecret (
      secretOp
        [
          "mcpServers"
          "api"
        ]
        {
          enabled = true;
          transport = {
            type = "http";
            url = "https://example.com/mcp";
            headers = [
              {
                name = "Authorization ";
                value = "Bearer tok_secret";
                sensitive = false;
              }
            ];
          };
        }
    );
    assert evalRejectsSecret (
      secretOp
        [
          "mcpServers"
          "apiShort"
        ]
        {
          url = "https://example.com/mcp";
          headers = {
            Authorization = "Bearer tok_secret";
          };
        }
    );
    assert
      let
        nbsp = builtins.fromJSON ''"\u00a0"'';
      in
      evalRejectsSecret (
        secretOp [
          "providerInstances"
          "opencode"
          "config"
          "serverUrl"
        ] "${nbsp}https://user:pass@opencode.internal:4096"
      )
      && evalRejectsSecret (
        secretOp
          [
            "mcpServers"
            "apiNbsp"
          ]
          {
            enabled = true;
            transport = {
              type = "http";
              url = "https://example.com/mcp";
              headers = [
                {
                  name = "Authorization${nbsp}";
                  value = "Bearer tok_secret";
                  sensitive = false;
                }
              ];
            };
          }
      )
      && evalRejectsSecret (
        secretOp
          [
            "mcpServers"
            "apiShortNbsp"
          ]
          {
            url = "https://example.com/mcp";
            headers = {
              "Authorization${nbsp}" = "Bearer tok_secret";
            };
          }
      );
    assert oracleLib.assertNoManifestSecrets (
      secretOp
        [
          "cloudSpeechCredentials"
          "openai"
        ]
        {
          provider = "1password";
          reference = "op://vault/openai/key";
        }
    );
    assert oracleLib.assertNoManifestSecrets (
      secretOp
        [
          "sourceControlHosts"
          "github"
          "tokens"
          "github.com"
        ]
        {
          provider = "1password";
          reference = "op://vault/github/token";
        }
    );
    pkgs.runCommand "iced-t3-oracle-live-negative"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        inherit introspection t3Bin;
        oracleBin = "${t3Oracle}/bin/t3-oracle";
        codecPath = ../releases/upstream.codec.mjs;
        factsPath = ../releases/upstream.facts.json;
        secretRulesPath = ../data/secret-rules.json;
        runtimeOut = "${runtime}";
        scannerScript = runtimeLib.featureScanner pkgs;
        forkFeaturesJson = pkgs.writeText "iced-t3-fork-features.json" (
          builtins.toJSON (
            map
              (name: {
                inherit name;
                markers = runtimeLib.defaultFeatureMarkers.${name};
              })
              [
                "environmentTags"
                "sensitiveProviderInstances"
                "selfTextGeneration"
                "hiddenOptionValues"
                "elevation"
              ]
          )
        );
        inherit (builtins) storeDir;
      }
      ''
        python3 - <<'PY'
        import json, os, subprocess, tempfile

        t3_bin = os.environ["t3Bin"]
        oracle_bin = os.environ["oracleBin"]
        introspection_path = os.environ["introspection"]
        schema_path = "${../manifest/schema.json}"
        codec_path = os.environ["codecPath"]
        facts_path = os.environ["factsPath"]
        secret_rules_path = os.environ["secretRulesPath"]

        intro = json.loads(open(introspection_path, encoding="utf-8").read())
        defaults = intro["defaults"]
        facts = json.loads(open(facts_path, encoding="utf-8").read())

        base_targets = {
            "serverSettings": {
                "relativePath": "settings.json",
                "format": "json-object",
                "permissions": "0600",
            }
        }

        def run_oracle(manifest):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
                json.dump(manifest, tf)
                mpath = tf.name
            try:
                res = subprocess.run(
                    [
                        oracle_bin,
                        "validate",
                        "--t3-bin", t3_bin,
                        "--manifest", mpath,
                        "--schema", schema_path,
                        "--introspection", introspection_path,
                        "--codec", codec_path,
                        "--facts", facts_path,
                        "--secret-rules", secret_rules_path,
                    ],
                    text=True,
                    capture_output=True,
                )
                return res.returncode, (res.stdout + "\n" + res.stderr).strip()
            finally:
                os.unlink(mpath)

        def expect_oracle_failure(name, manifest, required_substrings, forbidden_substrings=()):
            rc, combined = run_oracle(manifest)
            assert rc != 0, f"{name}: expected failure, got rc=0: {combined}"
            for sub in required_substrings:
                assert sub in combined, f"{name}: missing {sub!r} in output:\n{combined}"
            for sub in forbidden_substrings:
                assert sub not in combined, f"{name}: unexpected {sub!r} in output:\n{combined}"
            print(f"PASS negative [{name}]: rc={rc}")

        dead_key = "__iced_t3_nonexistent_setting_canary__"
        expect_oracle_failure(
            "dead-key",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "dead-key-op",
                        "target": "serverSettings",
                        "path": [dead_key],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": True,
                        "retire": "none",
                        "source": f"programs.t3.settings.{dead_key}",
                    }
                ],
            },
            [dead_key, f"programs.t3.settings.{dead_key}"],
        )

        typed_key = next(
            k
            for k in sorted(defaults)
            if "." not in k
            and defaults[k].get("hasDefault") is True
            and isinstance(defaults[k].get("value"), (bool, int, float))
        )
        ok_key = next(
            k
            for k in sorted(defaults)
            if "." not in k
            and k != typed_key
            and defaults[k].get("hasDefault") is True
            and isinstance(defaults[k].get("value"), (bool, int, float, str))
        )
        expect_oracle_failure(
            "bad-type",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "ok-op",
                        "target": "serverSettings",
                        "path": [ok_key],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": defaults[ok_key]["value"],
                        "retire": "none",
                        "source": f"programs.t3.settings.{ok_key}",
                    },
                    {
                        "id": "bad-type-op",
                        "target": "serverSettings",
                        "path": [typed_key],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": "__iced_t3_not_valid_type__",
                        "retire": "none",
                        "source": f"programs.t3.settings.{typed_key}",
                    },
                ],
            },
            [typed_key, f"programs.t3.settings.{typed_key}"],
            [f"programs.t3.settings.{ok_key}"],
        )

        driver = facts["providers"]["defaultEnabledInstances"][0]
        expect_oracle_failure(
            "bad-driver-binaryPath",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "driver-inst",
                        "target": "serverSettings",
                        "path": ["providerInstances", driver],
                        "mode": "enforce",
                        "strategy": "recordEntry",
                        "value": {
                            "driver": driver,
                            "enabled": True,
                            "config": {"binaryPath": 12345},
                        },
                        "retire": "removeEntryIfOwned",
                        "source": f"programs.t3.providers.{driver}.binaryPath",
                    }
                ],
            },
            ["binaryPath", f"programs.t3.providers.{driver}.binaryPath"],
        )

        overlap_parent, overlap_child, overlap_val = next(
            (k.split(".", 1)[0], k.split(".", 1)[1], defaults[k]["value"])
            for k in sorted(defaults)
            if k.count(".") == 1
            and defaults[k].get("hasDefault") is True
            and isinstance(defaults[k].get("value"), (bool, int, float, str))
        )
        expect_oracle_failure(
            "overlapping-paths",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "overlap-parent",
                        "target": "serverSettings",
                        "path": [overlap_parent],
                        "mode": "default",
                        "strategy": "leaves",
                        "value": {overlap_child: overlap_val},
                        "retire": "none",
                        "source": f"programs.t3.settings.{overlap_parent}",
                    },
                    {
                        "id": "overlap-child",
                        "target": "serverSettings",
                        "path": [overlap_parent, overlap_child],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": overlap_val,
                        "retire": "none",
                        "source": f"programs.t3.settings.{overlap_parent}.{overlap_child}",
                    },
                ],
            },
            ["overlap-parent", "overlap-child"],
        )

        model_key = "defaultModelSelection" if "defaultModelSelection" in defaults else next(
            k for k in sorted(defaults) if "." not in k and k.endswith("ModelSelection")
        )
        expect_oracle_failure(
            "nonexistent-instanceId",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "bad-model-sel",
                        "target": "serverSettings",
                        "path": [model_key],
                        "mode": "default",
                        "strategy": "atomic",
                        "value": {
                            "instanceId": "__iced_t3_nonexistent_provider__",
                            "model": "gpt-6-luna",
                        },
                        "retire": "none",
                        "source": f"programs.t3.settings.{model_key}",
                    }
                ],
            },
            ["__iced_t3_nonexistent_provider__", f"programs.t3.settings.{model_key}"],
        )

        def preference_manifest(instance_id, extra):
            return {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "model-preferences",
                        "target": "serverSettings",
                        "path": ["providerModelPreferences", instance_id],
                        "mode": "default",
                        "strategy": "recordEntry",
                        "value": {"hiddenModels": [], "modelOrder": ["gpt-6-luna"], **extra},
                        "retire": "removeEntryIfOwned",
                        "source": f"programs.t3.providers.{instance_id}",
                    }
                ],
            }

        rc, combined = run_oracle(preference_manifest(driver, {}))
        assert rc == 0, f"upstream must accept preferences without hiddenOptionValues:\n{combined}"
        for name, hidden in [
            ("hidden-option-values", {"gpt-6-luna": {"reasoningEffort": ["minimal"]}}),
            ("empty-hidden-option-values", {}),
        ]:
            expect_oracle_failure(
                name,
                preference_manifest(driver, {"hiddenOptionValues": hidden}),
                [f"programs.t3.providers.{driver} (policy providerModelPreferences)", "ManagedPolicyFileError", "providerModelPreferences"],
                ["cross-group policy error"],
            )

        reserved_theme = facts["themes"]["reservedIds"][0]
        expect_oracle_failure(
            "reserved-theme-id",
            {
                "schemaVersion": 1,
                "targets": {
                    **base_targets,
                    "themes": {
                        "relativePath": "themes",
                        "format": "theme-files",
                        "permissions": "0644",
                    },
                },
                "operations": [],
                "themes": {
                    reserved_theme: {
                        "sourcePath": "/nix/store/00000000000000000000000000000000-theme.json",
                        "contentHash": "sha256:" + "0" * 64,
                    }
                },
            },
            [reserved_theme],
        )

        for feat in json.loads(open(os.environ["forkFeaturesJson"], encoding="utf-8").read()):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as ff:
                json.dump([feat], ff)
                fpath = ff.name
            try:
                res = subprocess.run(
                    [
                        "python3",
                        os.environ["scannerScript"],
                        "--features", fpath,
                        "--store-dir", os.environ["storeDir"],
                        "--package", os.environ["runtimeOut"],
                        "--executable", t3_bin,
                        "--report", os.path.join(tempfile.gettempdir(), f"report-{feat['name']}.json"),
                    ],
                    text=True,
                    capture_output=True,
                )
                combined = (res.stdout + "\n" + res.stderr).strip()
                assert res.returncode != 0, (
                    f"feature scanner unexpectedly accepted fork feature {feat['name']}: {combined}"
                )
                assert feat["name"] in combined, (
                    f"feature scanner error missing feature name {feat['name']!r}: {combined}"
                )
                for marker in feat["markers"]:
                    assert marker in combined, (
                        f"feature scanner error missing marker {marker!r}: {combined}"
                    )
            finally:
                os.unlink(fpath)
        print("PASS negative [fork-features-rejected-by-scanner]")
        PY
        touch "$out"
      '';
}
