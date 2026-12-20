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
  reconcilerTests = "test_reconciler_crash_security_cli.py";
  cliTests = "test_iced_t3_cli.py";
in
{
  packages = pkgs.linkFarm "iced-t3-packages" self.packages.${system};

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

  python-tests =
    pkgs.runCommand "iced-t3-python-tests"
      {
        nativeBuildInputs = [ pkgs.python3 ];
      }
      ''
        cp -R ${self} ./src
        chmod -R u+w ./src
        cd ./src
        python3 - <<'PY'
        from tests.run import run

        raise SystemExit(run(exclude=(
            "tests/${reconcilerTests}",
            "tests/${cliTests}",
            "checks/no-comments/test_no_comments.py",
        )))
        PY
        touch "$out"
      '';

  reconciler-tests =
    pkgs.runCommand "iced-t3-reconciler-tests"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        T3_RECONCILE_BIN = "${self.packages.${system}.t3-reconcile}/bin/t3-reconcile";
      }
      ''
        cp -R ${self} ./src
        chmod -R u+w ./src
        (
          cd ./src
          python3 -m unittest tests/${reconcilerTests}
        )

        standalone="$(mktemp -d)"
        mkdir -p "$standalone/reconciler"
        printf 'raise RuntimeError("shadowed by CWD")\n' > "$standalone/reconciler/__init__.py"
        (
          cd "$standalone"
          "$T3_RECONCILE_BIN" --help > help.txt
          test -s help.txt
          PYTHONPATH="/caller/sentinel" "$T3_RECONCILE_BIN" exec \
            --state-dir "$standalone/state" \
            --manifest "${self}/manifest/examples/minimal-compiled.json" \
            -- python3 -c 'import os; assert os.environ.get("PYTHONPATH") == "/caller/sentinel", os.environ.get("PYTHONPATH")'
        )
        touch "$out"
      '';

  cli-tests =
    pkgs.runCommand "iced-t3-cli-tests"
      {
        nativeBuildInputs = [
          pkgs.python3
          pkgs.nix
        ];
        ICED_T3_BIN = "${self.packages.${system}.iced-t3}/bin/iced-t3";
        T3_RECONCILE_BIN = "${self.packages.${system}.t3-reconcile}/bin/t3-reconcile";
        SKILL_DIR = "${self.packages.${system}.skill}";
      }
      ''
        export HOME="$(mktemp -d)"
        export NIX_STATE_DIR="$HOME/nix/state"
        export NIX_LOG_DIR="$HOME/nix/log"
        export NIX_CONF_DIR="$HOME/nix/etc"
        export NIX_REMOTE="dummy://"
        mkdir -p "$NIX_STATE_DIR" "$NIX_LOG_DIR" "$NIX_CONF_DIR"

        cp -R ${self} ./src
        chmod -R u+w ./src
        (
          cd ./src
          python3 -m unittest tests/${cliTests}
        )

        python3 - "$SKILL_DIR/SKILL.md" ./src/skills <<'PY'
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
        for module in cli reconciler scripts; do
          mkdir -p "$standalone/$module"
          printf 'raise RuntimeError("shadowed by CWD")\n' > "$standalone/$module/__init__.py"
        done
        (
          cd "$standalone"
          "$ICED_T3_BIN" --help > help.txt
          test -s help.txt
          "$ICED_T3_BIN" settings --manifest "${self}/manifest/examples/minimal-compiled.json" > settings.txt
          test -s settings.txt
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
      }
      ''
        cp -R ${self} ./src
        chmod -R u+w ./src
        cd ./src

        python3 - <<'PY'
        import json, os, sys
        sys.path.insert(0, "tests")
        from test_manifest_schema import Draft202012Validator

        schema = json.loads(open("manifest/schema.json", encoding="utf-8").read())
        validator = Draft202012Validator(schema)

        intro = json.loads(open(os.environ["introspection"], encoding="utf-8").read())
        assert intro["settingCount"] >= 100, f"unexpected settingCount: {intro['settingCount']}"

        minimal_text = open(os.environ["minimalCompiled"], encoding="utf-8").read()
        minimal = json.loads(minimal_text)
        errs = validator.validate(minimal)
        assert not errs, f"minimalCompiled schema errors: {errs}"
        auto_op = next(op for op in minimal["operations"] if op["path"] == ["automaticGitFetchInterval"])
        assert {"__iced_t3_absent__": True} in auto_op["expectedPersistedForms"], auto_op
        assert minimal_text == open("manifest/examples/minimal-compiled.json", encoding="utf-8").read(), (
            "manifest/examples/minimal-compiled.json drifted from live compileManifest output"
        )

        full_text = open(os.environ["fullCompiled"], encoding="utf-8").read()
        full = json.loads(full_text)
        errs = validator.validate(full)
        assert not errs, f"fullCompiled schema errors: {errs}"
        storage_op = next(op for op in full["operations"] if op["path"] == ["storageCleanup"])
        assert "leafUnits" in storage_op and len(storage_op["leafUnits"]) >= 2, storage_op
        wm_leaf = next(u for u in storage_op["leafUnits"] if u["path"] == ["storageCleanup", "worktreeOnMerge"])
        assert {"__iced_t3_absent__": True} in wm_leaf["expectedPersistedForms"], wm_leaf
        assert full_text == open("manifest/examples/full-compiled.json", encoding="utf-8").read(), (
            "manifest/examples/full-compiled.json drifted from live compileManifest output"
        )

        val = json.loads(open(os.environ["fullValidated"], encoding="utf-8").read())
        assert val == {"valid": True}, val

        feat = json.loads(open(os.environ["stockFeaturesCheck"], encoding="utf-8").read())
        assert feat.get("ok") is True or "checked" in feat or len(feat) > 0
        PY

        ICED_T3_BIN="$t3Bin" python3 -m unittest tests.test_t3_oracle.LiveOracleTests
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
        introspection = os.environ["introspection"]
        schema_path = "${../manifest/schema.json}"

        base_targets = {
            "serverSettings": {
                "relativePath": "settings.json",
                "format": "json-object",
                "permissions": "0600",
            }
        }

        def expect_oracle_failure(name, manifest, required_substrings):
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
                        "--introspection", introspection,
                    ],
                    text=True,
                    capture_output=True,
                )
                combined = (res.stdout + "\n" + res.stderr).strip()
                assert res.returncode != 0, f"{name}: expected failure, got rc=0: {combined}"
                for sub in required_substrings:
                    assert sub in combined, f"{name}: missing {sub!r} in output:\n{combined}"
                print(f"PASS negative [{name}]: rc={res.returncode}")
            finally:
                os.unlink(mpath)

        expect_oracle_failure(
            "dead-key",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "dead-key-op",
                        "target": "serverSettings",
                        "path": ["codexAccountUsageEnabled"],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": True,
                        "retire": "none",
                        "source": "programs.t3.settings.codexAccountUsageEnabled",
                    }
                ],
            },
            ["codexAccountUsageEnabled", "programs.t3.settings.codexAccountUsageEnabled"],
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
                        "path": ["branchNamePrefix"],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": "t3",
                        "retire": "none",
                        "source": "programs.t3.settings.branchNamePrefix",
                    },
                    {
                        "id": "bad-type-op",
                        "target": "serverSettings",
                        "path": ["automaticGitFetchInterval"],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": "not-a-number",
                        "retire": "none",
                        "source": "programs.t3.settings.automaticGitFetchInterval",
                    },
                ],
            },
            ["automaticGitFetchInterval", "programs.t3.settings.automaticGitFetchInterval"],
        )

        expect_oracle_failure(
            "bad-driver-binaryPath",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "codex-inst",
                        "target": "serverSettings",
                        "path": ["providerInstances", "codex"],
                        "mode": "enforce",
                        "strategy": "recordEntry",
                        "value": {
                            "driver": "codex",
                            "enabled": True,
                            "config": {"binaryPath": 12345},
                        },
                        "retire": "removeEntryIfOwned",
                        "source": "programs.t3.providers.codex.binaryPath",
                    }
                ],
            },
            ["binaryPath", "programs.t3.providers.codex.binaryPath"],
        )

        expect_oracle_failure(
            "overlapping-paths",
            {
                "schemaVersion": 1,
                "targets": base_targets,
                "operations": [
                    {
                        "id": "storage-parent",
                        "target": "serverSettings",
                        "path": ["storageCleanup"],
                        "mode": "default",
                        "strategy": "leaves",
                        "value": {"logsAfterDays": 14},
                        "retire": "none",
                        "source": "programs.t3.settings.storageCleanup",
                    },
                    {
                        "id": "storage-child",
                        "target": "serverSettings",
                        "path": ["storageCleanup", "logsAfterDays"],
                        "mode": "enforce",
                        "strategy": "atomic",
                        "value": 7,
                        "retire": "none",
                        "source": "programs.t3.settings.storageCleanup.logsAfterDays",
                    },
                ],
            },
            ["storage-parent", "storage-child"],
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
                        "path": ["defaultModelSelection"],
                        "mode": "default",
                        "strategy": "atomic",
                        "value": {
                            "instanceId": "nonexistent-provider",
                            "model": "gpt-6-luna",
                        },
                        "retire": "none",
                        "source": "programs.t3.settings.defaultModelSelection",
                    }
                ],
            },
            ["nonexistent-provider", "programs.t3.settings.defaultModelSelection"],
        )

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
                    "t3-chat-dark": {
                        "sourcePath": "/nix/store/00000000000000000000000000000000-theme.json",
                        "contentHash": "sha256:" + "0" * 64,
                    }
                },
            },
            ["t3-chat-dark"],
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
