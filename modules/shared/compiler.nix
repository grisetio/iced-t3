# Compile the evaluated `programs.t3` options into a raw reconciler manifest
# (`#/$defs/rawManifest` in manifest/schema.json).
#
# `compile cfg` never throws on user mistakes it can describe: it returns
# `assertions` and leaves the offending operation out, so the module system
# reports every problem at once. Plaintext secrets are the exception: reading
# `rawManifest` throws before the manifest can reach `toJSON` or the store.
{
  lib,
  pkgs,
  oracleLib,
}:
let
  inherit (builtins)
    attrNames
    concatMap
    concatStringsSep
    elem
    filter
    isAttrs
    isBool
    isList
    isPath
    isString
    length
    ;

  secrets = import ./secrets.nix { inherit lib oracleLib; };

  # Per-theme byte limit enforced by the T3 runtime (v0.1.16: 6 * 100000 + 16384).
  maxThemeBytes = 616384;

  # Mirrors of scripts/t3_oracle.py enablement constants.
  defaultDisabledDrivers = [
    "cursor"
    "fx"
    "kiro"
    "muse"
    "pi"
    "opencode"
    "antigravity"
  ];
  alwaysDisabledDrivers = [ "grok" ];

  targets = {
    serverSettings = {
      relativePath = "settings.json";
      format = "json-object";
      permissions = "0600";
    };
    desktopSettings = {
      relativePath = "desktop-settings.json";
      format = "json-object";
      permissions = "0600";
    };
    clientSettings = {
      relativePath = "client-settings.json";
      format = "json-object";
      permissions = "0600";
    };
    keybindings = {
      relativePath = "keybindings.json";
      format = "json-array";
      permissions = "0644";
    };
    themes = {
      relativePath = "themes";
      format = "theme-files";
      permissions = "0644";
      dirPermissions = "0755";
    };
  };

  targetPrefix = {
    serverSettings = "server";
    desktopSettings = "desktop";
    clientSettings = "client";
  };

  roleSettingKeys = {
    default = "defaultModelSelection";
    textGeneration = "textGenerationModelSelection";
    fallback = "fallbackModelSelection";
    reviewGuide = "reviewGuideModelSelection";
    sourceControlWriter = "sourceControlWriterModelSelection";
    speechPostProcessing = "speechPostProcessingModelSelection";
  };
  roleSlots = attrNames roleSettingKeys;

  showSource =
    segments:
    lib.showAttrPath (
      [
        "programs"
        "t3"
      ]
      ++ segments
    );

  check = assertion: message: { inherit assertion message; };

  defaultRetire =
    strategy: mode:
    if mode == "seedOnce" then
      "none"
    else
      {
        atomic = "removeKey";
        leaves = "removeKey";
        recordEntry = "removeEntryIfOwned";
        setMembers = "removeOwnedMembers";
      }
      .${strategy};

  mkOp =
    {
      target,
      path,
      mode,
      strategy,
      value,
      retire,
      source,
      allowExternalInstance ? false,
    }:
    {
      id = "${targetPrefix.${target}}.${concatStringsSep "." path}";
      inherit
        target
        path
        mode
        strategy
        value
        retire
        source
        ;
    }
    // lib.optionalAttrs allowExternalInstance { allowExternalInstance = true; };

  # T3 setting names are dotted (as in `t3 policy settings`): split top-level
  # keys into path segments. Literal dots below the top level stay inside one
  # segment, for example `sourceControlHosts = { "github.com" = ...; }`.
  splitKey = lib.splitString ".";
  badKey = key: elem "" (splitKey key);

  isUnique = xs: length (lib.unique xs) == length xs;

  # -- Freeform settings -----------------------------------------------------

  compileFreeform =
    {
      target,
      section,
      optionName,
    }:
    let
      modeOps =
        concatMap
          (
            mode:
            lib.mapAttrsToList (
              key: value:
              mkOp {
                inherit target mode value;
                path = splitKey key;
                strategy = "atomic";
                retire = defaultRetire "atomic" mode;
                source = showSource [
                  optionName
                  mode
                  key
                ];
              }
            ) (section.${mode} or { })
          )
          (
            filter (m: (section.${m} or { }) != { }) [
              "enforce"
              "default"
              "seedOnce"
            ]
          );

      leafEntries = section.leaves or { };
      setEntries = section.setMembers or { };
      validLeaf = _: e: e.value != { } && !(e.mode == "seedOnce" && e.retire == "removeKey");
      validSet =
        _: e: isUnique e.value && !(e.mode == "seedOnce" && e.retire != null && e.retire != "none");

      leafOps = lib.mapAttrsToList (
        key: e:
        mkOp {
          inherit target;
          inherit (e) mode value;
          path = splitKey key;
          strategy = "leaves";
          retire = if e.retire != null then e.retire else defaultRetire "leaves" e.mode;
          source = showSource [
            optionName
            "leaves"
            key
          ];
        }
      ) (lib.filterAttrs validLeaf leafEntries);

      setOps = lib.mapAttrsToList (
        key: e:
        mkOp {
          inherit target;
          inherit (e) mode value;
          path = splitKey key;
          strategy = "setMembers";
          retire = if e.retire != null then e.retire else defaultRetire "setMembers" e.mode;
          source = showSource [
            optionName
            "setMembers"
            key
          ];
        }
      ) (lib.filterAttrs validSet setEntries);

      allKeys =
        concatMap (m: attrNames (section.${m} or { })) [
          "enforce"
          "default"
          "seedOnce"
        ]
        ++ attrNames leafEntries
        ++ attrNames setEntries;

      assertions = [
        (check (!(lib.any badKey allKeys))
          "programs.t3.${optionName}: setting keys must not have empty dotted segments: ${concatStringsSep ", " (filter badKey allKeys)}"
        )
      ]
      ++ lib.mapAttrsToList (
        key: e:
        check (e.value != { })
          "${
            showSource [
              optionName
              "leaves"
              key
            ]
          }.value must be a non-empty attrset (use settings.<mode> for an atomic value)"
      ) leafEntries
      ++ lib.mapAttrsToList (
        key: e:
        check (!(e.mode == "seedOnce" && e.retire == "removeKey"))
          "${
            showSource [
              optionName
              "leaves"
              key
            ]
          }: mode = \"seedOnce\" requires retire = \"none\" (seeded values are never retired)"
      ) leafEntries
      ++ lib.mapAttrsToList (
        key: e:
        check (isUnique e.value) "${
          showSource [
            optionName
            "setMembers"
            key
          ]
        }.value has duplicate members"
      ) setEntries
      ++ lib.mapAttrsToList (
        key: e:
        check (!(e.mode == "seedOnce" && e.retire != null && e.retire != "none"))
          "${
            showSource [
              optionName
              "setMembers"
              key
            ]
          }: mode = \"seedOnce\" requires retire = \"none\" (seeded values are never retired)"
      ) setEntries;
    in
    {
      operations = modeOps ++ leafOps ++ setOps;
      inherit assertions;
    };

  # -- Providers -------------------------------------------------------------

  normalizeEntries =
    entries:
    if entries == null then
      [ ]
    else if isAttrs entries then
      lib.mapAttrsToList (name: value: {
        inherit name value;
        sensitive = false;
      }) entries
    else
      map (e: {
        inherit (e) name value;
        sensitive = e.sensitive or false;
      }) entries;

  compileProvider =
    id: p:
    let
      where = showSource [
        "providers"
        id
      ];
      binaryPath = if p.package != null then lib.getExe p.package else p.binaryPath;
      typedConfig =
        lib.optionalAttrs (binaryPath != null) { inherit binaryPath; }
        // lib.optionalAttrs (p.launchArgs != null) {
          launchArgs = if isList p.launchArgs then lib.escapeShellArgs p.launchArgs else p.launchArgs;
        }
        // lib.optionalAttrs (p.homePath != null) { inherit (p) homePath; }
        // lib.optionalAttrs (p.customModels != [ ]) { inherit (p) customModels; };
      overlap = filter (k: typedConfig ? ${k}) (attrNames p.extraConfig);
      config = typedConfig // p.extraConfig;
      environment = map (e: { inherit (e) name value sensitive; }) p.environment;
      envNames = map (e: e.name) p.environment;
      value = {
        inherit (p) driver enabled;
      }
      // lib.optionalAttrs (p.displayName != null) { inherit (p) displayName; }
      // lib.optionalAttrs (environment != [ ]) { inherit environment; }
      // lib.optionalAttrs (config != { }) { inherit config; };
      strategy = if p.ownership == "leaves" then "leaves" else "recordEntry";
      retire =
        if p.retire != null then
          p.retire
        else if p.ownership == "leaves" then
          # Leaf retirement would strip `driver` while a user-edited sibling
          # survives, leaving an invalid entry. Keep the entry instead.
          "none"
        else
          "removeEntryIfOwned";
      active = p.enabled && (p.extraConfig.enabled or true) != false;
      assertions = [
        (check (p.driver != "") "${where}.driver must be a non-empty T3 driver name")
        (check (
          !(p.package != null && p.binaryPath != null)
        ) "${where}: set either package or binaryPath, not both")
        (check (overlap == [ ])
          "${where}.extraConfig repeats typed option(s) ${concatStringsSep ", " overlap}; set them only through the typed options"
        )
        (check (
          !(p.ownership == "leaves" && retire == "removeEntryIfOwned")
        ) "${where}: retire = \"removeEntryIfOwned\" requires ownership = \"recordEntry\"")
        (check (!(elem "" envNames)) "${where}.environment entries need a non-empty name")
        (check (isUnique envNames) "${where}.environment declares a variable more than once")
      ];
      valid = lib.all (a: a.assertion) assertions;
    in
    {
      inherit assertions value;
      operation = lib.optional valid (mkOp {
        target = "serverSettings";
        path = [
          "providerInstances"
          id
        ];
        inherit (p) mode;
        inherit strategy value retire;
        source = where;
      });
      sensitive = active && p.fork.sensitive;
      selfTextGeneration = active && p.fork.selfTextGeneration;
    };

  # -- MCP servers -----------------------------------------------------------

  normalizeTransport =
    t:
    let
      inferredType =
        if t ? type then
          t.type
        else if t ? command && !(t ? url) then
          "stdio"
        else if t ? url && !(t ? command) then
          "http"
        else
          null;
      base = t // lib.optionalAttrs (inferredType != null) { type = inferredType; };
    in
    base
    // lib.optionalAttrs ((base.type or null) == "stdio") {
      args = base.args or [ ];
      env = normalizeEntries (base.env or null);
    }
    // lib.optionalAttrs ((base.type or null) == "http") {
      headers = normalizeEntries (base.headers or null);
    };

  compileMcpServer =
    name: e:
    let
      where = showSource [
        "mcpServers"
        name
      ];
      stdioShorthand = e.command != null || e.args != null || e.env != null;
      httpShorthand = e.url != null || e.headers != null;
      ambiguousTransportShorthand =
        e.transport != null && !(e.transport ? type) && (e.transport ? command) && (e.transport ? url);
      transport =
        if e.transport != null then
          normalizeTransport e.transport
        else if e.command != null then
          {
            type = "stdio";
            inherit (e) command;
            args = if e.args == null then [ ] else e.args;
            env = normalizeEntries e.env;
          }
        else if e.url != null then
          {
            type = "http";
            inherit (e) url;
            headers = normalizeEntries e.headers;
          }
        else
          null;
      retire =
        if e.retire != null then
          e.retire
        else if e.mode == "seedOnce" then
          "none"
        else
          "removeEntryIfOwned";
      assertions = [
        (check (
          !(e.transport != null && (stdioShorthand || httpShorthand))
        ) "${where}: set either transport or the command/args/env or url/headers shorthand, not both")
        (check (
          !(stdioShorthand && httpShorthand)
        ) "${where}: command/args/env (stdio) and url/headers (http) are mutually exclusive")
        (check (
          !ambiguousTransportShorthand
        ) "${where}.transport: command (stdio) and url (http) shorthand are mutually exclusive")
        (check (
          (e.args == null && e.env == null) || e.command != null
        ) "${where}: args and env require command")
        (check (e.headers == null || e.url != null) "${where}: headers require url")
        (check (transport != null) "${where}: declare a transport, command, or url")
        (check (
          e.transport == null
          || ambiguousTransportShorthand
          || (isString (transport.type or null) && transport.type != "")
        ) "${where}.transport.type must be a non-empty string (or omit type with command or url shorthand)")
        (check (
          !(e.mode == "seedOnce" && retire != "none")
        ) "${where}: mode = \"seedOnce\" requires retire = \"none\"")
      ];
      valid = lib.all (a: a.assertion) assertions;
    in
    {
      inherit assertions;
      operation = lib.optional valid (mkOp {
        target = "serverSettings";
        path = [
          "mcpServers"
          name
        ];
        inherit (e) mode;
        strategy = "recordEntry";
        value = {
          enabled = e.enabledByDefault;
          inherit transport;
        };
        inherit retire;
        source = where;
      });
    };

  # -- Themes ----------------------------------------------------------------

  compileTheme =
    id: t:
    let
      where = showSource [
        "themes"
        id
      ];
      fromSettings = t.settings != null;
      fromSource = t.source != null;
      jsonText = builtins.toJSON t.settings + "\n";
      retire =
        if t.retire != null then
          t.retire
        else if t.mode == "seedOnce" then
          "none"
        else
          "removeFile";
      sourceOk = !fromSource || isPath t.source;
      size =
        if fromSettings then
          builtins.stringLength jsonText
        else if fromSource && sourceOk then
          builtins.stringLength (builtins.readFile t.source)
        else
          0;
      assertions = [
        (check (fromSettings != fromSource) "${where}: set exactly one of source or settings")
        (check sourceOk "${where}.source must be a Nix path literal (for example ./themes/${id}.json), so its hash is known at evaluation time")
        (check (
          size <= maxThemeBytes
        ) "${where}: theme JSON is ${toString size} bytes; T3 accepts at most ${toString maxThemeBytes}")
        (check (
          !(t.mode == "seedOnce" && retire != "none")
        ) "${where}: mode = \"seedOnce\" requires retire = \"none\"")
      ];
      valid = lib.all (a: a.assertion) assertions;
      spec =
        if fromSettings then
          {
            contentHash = "sha256:${builtins.hashString "sha256" jsonText}";
            sourcePath = "${pkgs.writeText "t3-theme-${id}.json" jsonText}";
          }
        else
          {
            contentHash = "sha256:${builtins.hashFile "sha256" t.source}";
            sourcePath = "${t.source}";
          };
    in
    {
      inherit assertions;
      theme = lib.optionalAttrs valid {
        ${id} = spec // {
          inherit (t) mode;
          inherit retire;
        };
      };
    };

  # -- Provider enablement (mirror of scripts/t3_oracle.py) ------------------

  instanceDisabled =
    instance:
    isAttrs instance
    && (
      (instance.enabled or null) == false
      || (isAttrs (instance.config or null) && (instance.config.enabled or null) == false)
    );

  providerEffectivelyEnabled =
    instance:
    let
      config = instance.config or null;
      instEnabled = if isBool (instance.enabled or null) then instance.enabled else null;
      configEnabled = if isAttrs config && isBool (config.enabled or null) then config.enabled else null;
    in
    if !(isAttrs instance) then
      false
    else if elem (instance.driver or null) alwaysDisabledDrivers || instanceDisabled instance then
      false
    else if instEnabled != null then
      instEnabled
    else if configEnabled != null then
      configEnabled
    else
      !(elem (instance.driver or null) defaultDisabledDrivers);

  # -- Compile ---------------------------------------------------------------

  compile =
    cfg:
    let
      # Providers.
      providerResults = lib.mapAttrs compileProvider cfg.providers;
      providerOps = concatMap (r: r.operation) (lib.attrValues providerResults);
      sensitiveInstances = filter (id: providerResults.${id}.sensitive) (attrNames providerResults);
      selfTextGenerationInstances = filter (id: providerResults.${id}.selfTextGeneration) (
        attrNames providerResults
      );

      preferenceIds = filter (
        id: cfg.providers.${id}.hiddenModels != [ ] || cfg.providers.${id}.modelOrder != [ ]
      ) (attrNames cfg.providers);
      # One record entry per instance, so preferences T3 or the user saved
      # for other instances survive activation and retirement.
      preferenceOps = map (
        id:
        mkOp {
          target = "serverSettings";
          path = [
            "providerModelPreferences"
            id
          ];
          mode = cfg.providerModelPreferencesMode;
          strategy = "recordEntry";
          value = {
            hiddenModels = lib.unique cfg.providers.${id}.hiddenModels;
            inherit (cfg.providers.${id}) modelOrder;
          };
          retire = defaultRetire "recordEntry" cfg.providerModelPreferencesMode;
          source = "${
            showSource [
              "providers"
              id
            ]
          }.{hiddenModels,modelOrder}";
        }
      ) preferenceIds;

      # MCP servers.
      mcpResults = lib.mapAttrs compileMcpServer cfg.mcpServers;
      mcpOps = concatMap (r: r.operation) (lib.attrValues mcpResults);

      # Themes.
      themeResults = lib.mapAttrs compileTheme cfg.themes;
      compiledThemes = lib.foldl' (acc: r: acc // r.theme) { } (lib.attrValues themeResults);

      defaultThemeOps =
        let
          name = cfg.defaultTheme;
          basis =
            if compiledThemes ? ${name} then
              "${name}:${compiledThemes.${name}.contentHash}"
            else
              "builtin:${name}";
          op =
            key: value:
            mkOp {
              target = "serverSettings";
              path = [ key ];
              mode = cfg.defaultThemeMode;
              strategy = "atomic";
              inherit value;
              retire = defaultRetire "atomic" cfg.defaultThemeMode;
              source = "programs.t3.defaultTheme";
            };
        in
        lib.optionals (name != null && name != "") [
          (op "defaultTheme" name)
          (op "defaultThemeSetAt" "nix:${builtins.substring 0 16 (builtins.hashString "sha256" basis)}")
        ];

      # Freeform settings.
      serverFreeform = compileFreeform {
        target = "serverSettings";
        section = cfg.settings;
        optionName = "settings";
      };
      desktopFreeform = compileFreeform {
        target = "desktopSettings";
        section = cfg.desktopSettings;
        optionName = "desktopSettings";
      };
      clientFreeform = compileFreeform {
        target = "clientSettings";
        section = cfg.clientSettings;
        optionName = "clientSettings";
      };

      # Keybindings.
      kb = cfg.keybindings;
      kbMode = if kb.enforce != [ ] then "enforce" else "default";
      kbRules = map (
        r:
        {
          inherit (r) key command;
        }
        // lib.optionalAttrs (r.when != null) { inherit (r) when; }
      ) (if kb.enforce != [ ] then kb.enforce else kb.default);
      keybindingOps = lib.optional (kbRules != [ ] && !(kb.enforce != [ ] && kb.default != [ ])) {
        id = "keybindings.rules";
        target = "keybindings";
        path = [ ];
        mode = kbMode;
        strategy = "keybindingRules";
        value = kbRules;
        retire = kb.retire;
        source = "programs.t3.keybindings.${kbMode}";
      };

      baseOperations =
        providerOps
        ++ preferenceOps
        ++ mcpOps
        ++ defaultThemeOps
        ++ serverFreeform.operations
        ++ desktopFreeform.operations
        ++ clientFreeform.operations
        ++ keybindingOps
        ++ cfg.extraOperations;

      # Roles. Enablement is judged against the same server settings the oracle
      # assembles from every declared serverSettings operation.
      declaredServer = lib.foldl' (
        acc: op:
        if (op.target or null) == "serverSettings" && isList (op.path or null) && op.path != [ ] then
          lib.recursiveUpdate acc (lib.setAttrByPath op.path (op.value or null))
        else
          acc
      ) { } baseOperations;
      declaredProviders =
        if isAttrs (declaredServer.providerInstances or null) then
          declaredServer.providerInstances
        else
          { };
      declaredGenerators =
        if isAttrs (declaredServer.textGenerators or null) then declaredServer.textGenerators else { };

      # Why an instance cannot back a selection in this slot, or null.
      instanceProblem =
        slot: allowExternal: id:
        let
          generatorAllowed = slot != "reviewGuide";
          inProviders = declaredProviders ? ${id};
          inGenerators = generatorAllowed && declaredGenerators ? ${id};
          provider = declaredProviders.${id};
          driver = toString (provider.driver or "");
        in
        if inProviders && !(providerEffectivelyEnabled provider) then
          if elem driver alwaysDisabledDrivers then
            "driver '${driver}' is always disabled"
          else if instanceDisabled provider then
            "provider instance is disabled"
          else
            "driver '${driver}' is disabled by default; set enabled = true"
        else if generatorAllowed && instanceDisabled (declaredGenerators.${id} or null) then
          "textGenerators entry is disabled"
        else if !(inProviders || inGenerators || allowExternal) then
          "instance is not declared in programs.t3.providers or settings.*.providerInstances${lib.optionalString generatorAllowed "/textGenerators"} (set allowExternalInstance = true for instances managed outside Nix)"
        else
          null;

      compileOptions =
        options:
        map (id: {
          inherit id;
          value = options.${id};
        }) (attrNames options);

      optionsProblems =
        where: options:
        lib.optional (lib.any (id: id == "") (attrNames options)) "${where}.options has an empty option id"
        ++ map (id: "${where}.options.${id} must be a non-empty string or a boolean") (
          filter (id: options.${id} == "") (attrNames options)
        );

      resolveRole =
        slot: spec:
        let
          where = showSource [
            "roles"
            slot
          ];
          allowExternal = spec.allowExternalInstance;
          mode = if spec.mode != null then spec.mode else cfg.rolesMode;
          retire = if spec.retire != null then spec.retire else defaultRetire "atomic" mode;
          candidates = if spec.selection != null then spec.selection else [ ];
          unknown = filter (n: !(cfg.models ? ${n})) candidates;
          problemOf = name: instanceProblem slot allowExternal cfg.models.${name}.t3.instanceId;
          chosenName =
            if spec.selection == null || unknown != [ ] then
              null
            else
              lib.findFirst (name: problemOf name == null) null candidates;
          t3 =
            if spec.rawSelection != null then
              spec.rawSelection
            else if chosenName != null then
              cfg.models.${chosenName}.t3
            else
              null;
          rawProblem =
            if spec.rawSelection != null then
              instanceProblem slot allowExternal spec.rawSelection.instanceId
            else
              null;
          describeCandidate =
            name: "${name} (instanceId '${cfg.models.${name}.t3.instanceId}': ${problemOf name})";
          assertions = [
            (check (
              (spec.selection != null) != (spec.rawSelection != null)
            ) "${where}: set exactly one of selection or rawSelection")
            (check (spec.selection != [ ]) "${where}.selection must name at least one model")
            (check (unknown == [ ])
              "${where} references unknown model(s) ${concatStringsSep ", " unknown}; define them in programs.t3.models (known: ${concatStringsSep ", " (attrNames cfg.models)})"
            )
            (check (spec.selection == null || candidates == [ ] || unknown != [ ] || chosenName != null)
              "${where}: no candidate model has a usable provider instance. Candidates: ${
                concatStringsSep "; " (map describeCandidate (if unknown == [ ] then candidates else [ ]))
              }"
            )
            (check (rawProblem == null)
              "${where}: instanceId '${
                spec.rawSelection.instanceId or ""
              }' cannot be used: ${toString rawProblem}"
            )
            (check (
              !(mode == "seedOnce" && retire != "none")
            ) "${where}: mode = \"seedOnce\" requires retire = \"none\"")
          ]
          ++ map (msg: check false msg) (
            if spec.rawSelection != null then optionsProblems where spec.rawSelection.options else [ ]
          );
          valid = t3 != null && lib.all (a: a.assertion) assertions;
          t3Options = if t3 == null then [ ] else compileOptions (t3.options or { });
          model = if chosenName != null then cfg.models.${chosenName} else null;
        in
        {
          inherit assertions;
          operation = lib.optional valid (mkOp {
            target = "serverSettings";
            path = [ roleSettingKeys.${slot} ];
            inherit mode retire;
            strategy = "atomic";
            value = {
              inherit (t3) instanceId model;
            }
            // lib.optionalAttrs (t3Options != [ ]) { options = t3Options; };
            source = where;
            allowExternalInstance = allowExternal;
          });
          resolved =
            if valid then
              {
                modelName = chosenName;
                t3 = {
                  inherit (t3) instanceId model;
                  options = t3.options or { };
                };
                inherit t3Options mode;
                claude = if model == null then null else model.claude;
                codex = if model == null then null else model.codex;
                agy = if model == null then null else model.agy;
              }
            else
              null;
        };

      roleResults = lib.genAttrs roleSlots (
        slot: if cfg.roles.${slot} == null then null else resolveRole slot cfg.roles.${slot}
      );
      setRoles = filter (slot: roleResults.${slot} != null) roleSlots;
      roleOps = concatMap (slot: roleResults.${slot}.operation) setRoles;
      resolvedRoles = lib.mapAttrs (_: r: if r == null then null else r.resolved) roleResults;

      modelAssertions = concatMap (
        name:
        let
          m = cfg.models.${name};
          where = showSource [
            "models"
            name
            "t3"
          ];
        in
        [
          (check (m.t3.instanceId != "") "${where}.instanceId must be non-empty")
          (check (m.t3.model != "") "${where}.model must be non-empty")
        ]
        ++ map (msg: check false msg) (optionsProblems where m.t3.options)
      ) (attrNames cfg.models);

      operations = baseOperations ++ roleOps;

      opIds = map (op: op.id or "") operations;
      duplicateIds = lib.unique (filter (id: lib.count (x: x == id) opIds > 1) opIds);
      sourcesOf =
        id:
        map (op: op.source or "programs.t3.extraOperations") (filter (op: (op.id or "") == id) operations);

      migrations = map (m: {
        inherit (m)
          id
          version
          target
          kind
          params
          ;
      }) cfg.migrations;

      # User-declared features plus the fork features the configuration uses;
      # passed straight to the oracle's feature check.
      requiredFeatures = lib.unique (
        (cfg.runtime.requiredFeatures or [ ])
        ++ lib.optional (sensitiveInstances != [ ]) "sensitiveProviderInstances"
        ++ lib.optional (selfTextGenerationInstances != [ ]) "selfTextGeneration"
      );

      assertions =
        concatMap (r: r.assertions) (lib.attrValues providerResults)
        ++ concatMap (r: r.assertions) (lib.attrValues mcpResults)
        ++ concatMap (r: r.assertions) (lib.attrValues themeResults)
        ++ concatMap (slot: roleResults.${slot}.assertions) setRoles
        ++ modelAssertions
        ++ serverFreeform.assertions
        ++ desktopFreeform.assertions
        ++ clientFreeform.assertions
        ++ [
          (check (
            !(kb.enforce != [ ] && kb.default != [ ])
          ) "programs.t3.keybindings: set either enforce or default, not both")
          (check (cfg.defaultTheme != "") "programs.t3.defaultTheme must be null or a non-empty theme id")
        ]
        ++ map (
          id:
          check false "programs.t3: operation id '${id}' is declared more than once, by ${concatStringsSep " and " (sourcesOf id)}; each setting may have one owner"
        ) duplicateIds;

      manifest = {
        schemaVersion = 1;
        inherit targets operations migrations;
        themes = compiledThemes;
      };
    in
    {
      inherit
        resolvedRoles
        sensitiveInstances
        selfTextGenerationInstances
        requiredFeatures
        assertions
        ;
      rawManifest = assertManifestSafe manifest;
      hasNonServerTargets =
        compiledThemes != { } || lib.any (op: (op.target or null) != "serverSettings") operations;
    };

  # Throws (naming the path, never the value) if the manifest carries a
  # plaintext secret; otherwise returns it unchanged.
  assertManifestSafe =
    manifest: builtins.seq (secrets.assertNoManifestExtraSecrets manifest) manifest;
in
{
  inherit
    compile
    assertManifestSafe
    targets
    roleSettingKeys
    providerEffectivelyEnabled
    ;
}
