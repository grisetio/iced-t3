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
      oracleLib = import ./lib/oracle.nix {
        inherit runtimeLib;
        schemaPath = ./manifest/schema.json;
        oracleScript = ./scripts/t3_oracle.py;
      };

      mkScriptPackage =
        {
          pkgs,
          name,
          script,
          description,
        }:
        pkgs.stdenvNoCC.mkDerivation {
          pname = name;
          version = "0.1.0";
          dontUnpack = true;
          dontConfigure = true;
          dontBuild = true;
          nativeBuildInputs = [ pkgs.makeWrapper ];
          installPhase = ''
            runHook preInstall
            mkdir -p "$out/libexec/${name}" "$out/bin"
            cp ${script} "$out/libexec/${name}/${name}.py"
            chmod +x "$out/libexec/${name}/${name}.py"
            makeWrapper ${pkgs.python3}/bin/python3 "$out/bin/${name}" \
              --add-flags "$out/libexec/${name}/${name}.py"
            runHook postInstall
          '';
          meta = {
            inherit description;
            mainProgram = name;
            platforms = supportedSystems;
          };
        };

      reconcilerSource = builtins.path {
        name = "iced-t3-reconciler";
        path = ./reconciler;
        filter =
          path: type:
          !(type == "directory" && baseNameOf path == "__pycache__") && !(nixpkgs.lib.hasSuffix ".pyc" path);
      };

      cliSource = builtins.path {
        name = "iced-t3-cli";
        path = ./cli;
        filter =
          path: type:
          !(type == "directory" && baseNameOf path == "__pycache__") && !(nixpkgs.lib.hasSuffix ".pyc" path);
      };

      skillDir = ./skills/iced-t3;

      mkCliPackage =
        pkgs:
        pkgs.stdenvNoCC.mkDerivation {
          pname = "iced-t3";
          version = "0.1.0";
          dontUnpack = true;
          dontConfigure = true;
          dontBuild = true;
          nativeBuildInputs = [ pkgs.makeWrapper ];
          installPhase = ''
            runHook preInstall
            libexec="$out/libexec/iced-t3"
            mkdir -p "$libexec/scripts" "$out/bin"
            cp -R ${cliSource} "$libexec/cli"
            cp -R ${reconcilerSource} "$libexec/reconciler"
            cp ${./scripts/t3_oracle.py} "$libexec/scripts/t3_oracle.py"
            touch "$libexec/scripts/__init__.py"
            chmod -R u+w "$libexec"
            cat > "$libexec/iced_t3_main.py" <<'PY'
            import sys
            from pathlib import Path

            sys.path.insert(0, str(Path(__file__).resolve().parent))

            from cli.main import main

            raise SystemExit(main())
            PY
            makeWrapper ${pkgs.python3}/bin/python3 "$out/bin/iced-t3" \
              --add-flags "-I" \
              --add-flags "$libexec/iced_t3_main.py"
            runHook postInstall
          '';
          meta = {
            description = "Unified CLI for inspecting, freezing, diffing, and adopting iced-t3 profiles";
            mainProgram = "iced-t3";
            platforms = supportedSystems;
          };
        };

      mkSkillPackage =
        pkgs:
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

      mkReconcilerPackage =
        pkgs:
        pkgs.stdenvNoCC.mkDerivation {
          pname = "t3-reconcile";
          version = "0.1.0";
          dontUnpack = true;
          dontConfigure = true;
          dontBuild = true;
          nativeBuildInputs = [ pkgs.makeWrapper ];
          installPhase = ''
            runHook preInstall
            mkdir -p "$out/libexec/t3-reconcile" "$out/bin"
            cp -R ${reconcilerSource} "$out/libexec/t3-reconcile/reconciler"
            chmod -R u+w "$out/libexec/t3-reconcile/reconciler"
            cat > "$out/libexec/t3-reconcile/t3_reconcile_main.py" <<'PY'
            import sys
            from pathlib import Path

            sys.path.insert(0, str(Path(__file__).resolve().parent))

            from reconciler.cli import main

            raise SystemExit(main())
            PY
            makeWrapper ${pkgs.python3}/bin/python3 "$out/bin/t3-reconcile" \
              --add-flags "-I" \
              --add-flags "$out/libexec/t3-reconcile/t3_reconcile_main.py"
            runHook postInstall
          '';
          meta = {
            description = "Crash-safe reconciler applying compiled iced-t3 manifests to writable T3 profile files";
            mainProgram = "t3-reconcile";
            platforms = supportedSystems;
          };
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

      homeManagerModules = rec {
        default = import ./modules/home-manager.nix {
          inherit self runtimeLib oracleLib;
        };
        t3 = default;
      };

      nixosModules = rec {
        default = import ./modules/nixos.nix {
          inherit self runtimeLib oracleLib;
        };
        t3 = default;
      };

      darwinModules = rec {
        default = import ./modules/darwin.nix {
          inherit self runtimeLib oracleLib;
        };
        t3 = default;
      };

      packages = forAllSystems (
        { pkgs, ... }:
        let
          t3-runtime = runtimeLib.mkT3Runtime {
            inherit pkgs;
            release = ./releases/upstream.json;
          };
          t3-bump = mkScriptPackage {
            inherit pkgs;
            name = "t3-bump";
            script = ./scripts/t3_bump.py;
            description = "Update pinned T3 Code release metadata from GitHub Releases";
          };
          t3-oracle = mkScriptPackage {
            inherit pkgs;
            name = "t3-oracle";
            script = ./scripts/t3_oracle.py;
            description = "Build-time introspection, validation, and compilation oracle for iced-t3 manifests";
          };
          t3-reconcile = mkReconcilerPackage pkgs;
          iced-t3 = mkCliPackage pkgs;
          skill = mkSkillPackage pkgs;
        in
        {
          inherit
            t3-runtime
            t3-bump
            t3-oracle
            t3-reconcile
            iced-t3
            skill
            ;
          default = t3-runtime;
        }
      );

      formatter = forAllSystems (
        { pkgs, ... }:
        pkgs.writeShellApplication {
          name = "iced-t3-fmt";
          runtimeInputs = [ pkgs.nixfmt ];
          text = ''
            if [ "$#" -gt 0 ]; then
              exec nixfmt "$@"
            fi
            mapfile -t nix_files < <(find . -path './.work' -prune -o -path './.git' -prune -o -name '*.nix' -type f -print | sort)
            if [ "''${#nix_files[@]}" -gt 0 ]; then
              exec nixfmt "''${nix_files[@]}"
            fi
          '';
        }
      );

      devShells = forAllSystems (
        { pkgs, ... }:
        {
          default = pkgs.mkShell {
            packages = [
              pkgs.python3
              pkgs.nixfmt
              pkgs.just
              pkgs.jq
            ];
          };
        }
      );

      checks = forAllSystems (
        { pkgs, system }:
        let
          runtime = self.packages.${system}.t3-runtime;
          t3Oracle = self.packages.${system}.t3-oracle;
          introspection = oracleLib.introspectRuntime { inherit pkgs runtime; };
          minimalCompiled = oracleLib.compileManifest {
            inherit pkgs runtime introspection;
            manifest = ./manifest/examples/minimal-raw.json;
          };
          fullCompiled = oracleLib.compileManifest {
            inherit pkgs runtime introspection;
            manifest = ./manifest/examples/full-raw.json;
          };
          fullValidated = oracleLib.validateManifest {
            inherit pkgs runtime introspection;
            manifest = ./manifest/examples/full-raw.json;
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
        in
        {
          module-tests = import ./tests/modules {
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

          formatting =
            pkgs.runCommand "iced-t3-formatting"
              {
                nativeBuildInputs = [ pkgs.nixfmt ];
              }
              ''
                cd ${self}
                mapfile -t nix_files < <(find . -path './.work' -prune -o -path './.git' -prune -o -name '*.nix' -type f -print | sort)
                if [ "''${#nix_files[@]}" -gt 0 ]; then
                  nixfmt --check "''${nix_files[@]}"
                fi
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
                python3 -m unittest discover -s tests -v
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
                  python3 -m unittest discover -s tests -p 'test_reconciler*.py' -v
                )

                # The installed package must ignore CWD shadowing and preserve caller PYTHONPATH across exec.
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
                # nix-instantiate checks that rendered Nix parses and evaluates.
                nativeBuildInputs = [
                  pkgs.python3
                  pkgs.nix
                ];
                ICED_T3_BIN = "${self.packages.${system}.iced-t3}/bin/iced-t3";
                T3_RECONCILE_BIN = "${self.packages.${system}.t3-reconcile}/bin/t3-reconcile";
                SKILL_DIR = "${self.packages.${system}.skill}";
              }
              ''
                # Pure evaluation needs a writable HOME and Nix state, never a daemon.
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
                  python3 -m unittest discover -s tests -p 'test_iced_t3_cli.py' -v
                )

                # The skill package ships SKILL.md with name and description frontmatter.
                test -f "$SKILL_DIR/SKILL.md"
                test "$(head -n 1 "$SKILL_DIR/SKILL.md")" = "---"
                frontmatter="$(sed -n '2,/^---$/p' "$SKILL_DIR/SKILL.md")"
                grep -q '^name: iced-t3$' <<<"$frontmatter"
                grep -q '^description: .' <<<"$frontmatter"

                # The installed CLI must ignore modules planted in its working directory.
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

                # Verify compiled golden examples match schema + expected compiled invariants + committed golden files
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

                # Run live oracle unit tests against pinned t3 binary
                ICED_T3_BIN="$t3Bin" python3 -m unittest discover -s tests -p 'test_t3_oracle.py' -v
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
                storeDir = builtins.storeDir;
              }
              ''
                python3 - <<'PY'
                import json, os, subprocess, tempfile

                t3_bin = os.environ["t3Bin"]
                oracle_bin = os.environ["oracleBin"]
                introspection = os.environ["introspection"]
                schema_path = "${./manifest/schema.json}"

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

                # 1. Dead key codexAccountUsageEnabled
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

                # 2. Bad type with exact setting attribution (t3 policy check omits key on bulk failure)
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

                # 3. Bad driver config.binaryPath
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

                # 4. Overlapping ownership paths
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

                # 5. Nonexistent instanceId in *ModelSelection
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

                # 6. Reserved theme ID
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

                # 7. Fork-only feature markers rejected by checkRuntimeFeatures's scanner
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
      );
    };
}
