{
  lib,
  pkgs,
  upstreamRuntime ? null,
  ...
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

  secrets = import ./secrets.nix { inherit lib; };
  facts = builtins.fromJSON (builtins.readFile ../../releases/upstream.facts.json);
  inherit (facts.providers) defaultDisabledDrivers alwaysDisabledDrivers;

  targets = {
    serverSettings = {
      relativePath = "settings.json";
      consumer = "server";
      persistence = "sparse";
      format = "json-object";
      permissions = "0600";
    };
    desktopSettings = {
      relativePath = "desktop-settings.json";
      persistence = "sparse";
      format = "json-object";
      permissions = "0600";
    };
    clientSettings = {
      relativePath = "client-settings.json";
      persistence = "dense";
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
      themeBackgroundPrecedence = facts.themes.backgroundExtensions;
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

  splitKey = lib.splitString ".";
  badKey = key: elem "" (splitKey key);

  isUnique = xs: length (lib.unique xs) == length xs;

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
          launchArgs =
            assert secrets.assertNoSecretsAt [ "providerInstances" id "config" "launchArgs" ] p.launchArgs;
            if isList p.launchArgs then lib.escapeShellArgs p.launchArgs else p.launchArgs;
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

  normalizeHiddenOptionValues =
    models:
    lib.filterAttrs (_: options: options != { }) (
      lib.mapAttrs (
        _: options: lib.filterAttrs (_: values: values != [ ]) (lib.mapAttrs (_: lib.unique) options)
      ) models
    );

  compilePreference =
    mode: id: p:
    let
      where = showSource [
        "providers"
        id
      ];
      validKey = key: lib.trim key != "" && key != "outPath";
      assertions = [
        (check (lib.all validKey (attrNames p.hiddenOptionValues)) "${where}.hiddenOptionValues: model names must not be blank or \"outPath\"")
      ]
      ++ lib.mapAttrsToList (
        model: options:
        check (lib.all validKey (attrNames options)) "${
          showSource [
            "providers"
            id
            "hiddenOptionValues"
            model
          ]
        }: option ids must not be blank or \"outPath\""
      ) p.hiddenOptionValues;
      valid = lib.all (a: a.assertion) assertions;
      hiddenOptionValues = normalizeHiddenOptionValues p.hiddenOptionValues;
      hidesOptions = hiddenOptionValues != { };
      fields =
        if hidesOptions then
          "{hiddenModels,hiddenOptionValues,modelOrder}"
        else
          "{hiddenModels,modelOrder}";
    in
    {
      inherit assertions;
      operation =
        lib.optional (valid && (p.hiddenModels != [ ] || p.modelOrder != [ ] || hidesOptions))
          (mkOp {
            target = "serverSettings";
            path = [
              "providerModelPreferences"
              id
            ];
            inherit mode;
            strategy = "recordEntry";
            value = {
              hiddenModels = lib.unique p.hiddenModels;
              inherit (p) modelOrder;
            }
            // lib.optionalAttrs hidesOptions { inherit hiddenOptionValues; };
            retire = defaultRetire "recordEntry" mode;
            source = "${where}.${fields}";
          });
    };

  normalizeTransport =
    t:
    let
      inferredType =
        t.type or (
          if t ? command && !(t ? url) then
            "stdio"
          else if t ? url && !(t ? command) then
            "http"
          else
            null
        );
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
      retire = if e.retire != null then e.retire else defaultRetire "recordEntry" e.mode;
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

  compileTheme =
    id: t:
    let
      where = showSource [
        "themes"
        id
      ];
      fromSettings = t.settings != null;
      fromSource = t.source != null;
      sourceOk = !fromSource || isPath t.source;
      original = if fromSource && sourceOk then builtins.readFile t.source else null;
      document = if original != null then builtins.fromJSON original else t.settings;
      css = if t.cssFile != null then builtins.readFile t.cssFile else t.css;
      withCss = document // lib.optionalAttrs (css != null) { inherit css; };
      keepSource = fromSource && css == null;
      jsonText = if keepSource then original else builtins.toJSON withCss + "\n";
      size = builtins.stringLength jsonText;
      retire =
        if t.retire != null then
          t.retire
        else if t.mode == "seedOnce" then
          "none"
        else
          "removeFile";
      extension = lib.toLower (lib.last (lib.splitString "." (baseNameOf t.background)));
      assertions = [
        (check (
          builtins.match "[a-z0-9][a-z0-9-]{0,47}" id != null && !elem id facts.themes.reservedIds
        ) "${where}: invalid or reserved T3 theme id")
        (check (fromSettings != fromSource) "${where}: set exactly one of source or settings")
        (check sourceOk "${where}.source must be a Nix path literal (for example ./themes/${id}.json), so its hash is known at evaluation time")
        (check (isAttrs document) "${where}: theme JSON must be an object")
        (check (t.css == null || t.cssFile == null) "${where}: set only one of css and cssFile")
        (check (
          css == null || !(document ? css)
        ) "${where}: do not declare CSS both in the theme JSON and separately")
        (check (
          t.background == null
          || (lib.hasInfix "." (baseNameOf t.background) && elem extension facts.themes.backgroundExtensions)
        ) "${where}: unsupported background image extension")
        (check (
          !isAttrs document || size <= facts.themes.maxFileBytes
        ) "${where}: theme JSON exceeds ${toString facts.themes.maxFileBytes} bytes")
        (check (
          !(t.mode == "seedOnce" && retire != "none")
        ) "${where}: mode = \"seedOnce\" requires retire = \"none\"")
      ];
      valid = lib.all (a: a.assertion) assertions;
      spec = {
        inherit (t) mode;
        inherit retire;
        contentHash = "sha256:${builtins.hashString "sha256" jsonText}";
        sourcePath =
          if keepSource then "${t.source}" else "${pkgs.writeText "t3-theme-${id}.json" jsonText}";
      }
      // lib.optionalAttrs (t.background != null) {
        background = {
          inherit extension;
          sourcePath = "${t.background}";
          contentHash = "sha256:${builtins.hashFile "sha256" t.background}";
        };
      };
    in
    assert secrets.assertNoSecretsAt [ "themes" id ] document;
    assert secrets.assertNoSecretsAt [ "themes" id "css" ] css;
    {
      inherit assertions;
      theme = lib.optionalAttrs valid { ${id} = spec; };
    };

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

  compile =
    cfg:
    let
      providerResults = lib.mapAttrs compileProvider cfg.providers;
      providerOps = concatMap (r: r.operation) (lib.attrValues providerResults);
      sensitiveInstances = filter (id: providerResults.${id}.sensitive) (attrNames providerResults);
      selfTextGenerationInstances = filter (id: providerResults.${id}.selfTextGeneration) (
        attrNames providerResults
      );

      preferenceResults = lib.mapAttrs (compilePreference cfg.providerModelPreferencesMode) cfg.providers;
      preferenceOps = concatMap (r: r.operation) (lib.attrValues preferenceResults);

      mcpResults = lib.mapAttrs compileMcpServer cfg.mcpServers;
      mcpOps = concatMap (r: r.operation) (lib.attrValues mcpResults);

      themeResults = lib.mapAttrs compileTheme cfg.themes;
      compiledThemes = lib.foldl' (acc: r: acc // r.theme) { } (lib.attrValues themeResults);

      stamped =
        key: metadata:
        let
          value = cfg.${key};
          mode = cfg."${key}Mode";
          stampPath = [ "${key}SetAt" ];
        in
        lib.optional (value != null) (
          mkOp {
            target = "serverSettings";
            path = [ key ];
            inherit mode value;
            strategy = "atomic";
            retire = defaultRetire "atomic" mode;
            source = "programs.t3.${key}";
          }
          // {
            inherit stampPath;
          }
          // metadata
        );
      appearanceGroup = {
        coupledGroup = "appearance-theme";
      };
      themeDependency =
        let
          id = cfg.defaultTheme;
          theme = compiledThemes.${id} or { };
        in
        builtins.toJSON {
          inherit id;
          json = theme.contentHash or null;
          background = theme.background.contentHash or null;
        };
      seedOps =
        stamped "defaultTheme" (
          appearanceGroup
          // {
            dependencyHash = "sha256:${builtins.hashString "sha256" themeDependency}";
            absorbLegacyUnitPaths = [ [ "defaultThemeSetAt" ] ];
          }
        )
        ++ stamped "defaultAppearance" appearanceGroup
        ++ stamped "defaultSidebarRowLayout" { };
      frontend = cfg.desktop.customFrontend.directory;
      frontendOps = lib.optional (frontend != null) (mkOp {
        target = "desktopSettings";
        path = [ "customFrontend" ];
        mode = "default";
        strategy = "atomic";
        value.directory = "${frontend}";
        retire = "removeKey";
        source = "programs.t3.desktop.customFrontend.directory";
      });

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
        inherit (kb) retire;
        source = "programs.t3.keybindings.${kbMode}";
      };

      baseOperations =
        providerOps
        ++ preferenceOps
        ++ mcpOps
        ++ seedOps
        ++ frontendOps
        ++ serverFreeform.operations
        ++ desktopFreeform.operations
        ++ clientFreeform.operations
        ++ keybindingOps
        ++ cfg.extraOperations;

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
      declaredPreferences =
        if isAttrs (declaredServer.providerModelPreferences or null) then
          declaredServer.providerModelPreferences
        else
          { };
      declaresHiddenOptionValues = lib.any (entry: isAttrs entry && entry ? hiddenOptionValues) (
        lib.attrValues declaredPreferences
      );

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

      stamps = filter (op: op ? stampPath) operations;
      stampAvailable =
        op:
        let
          overlaps = path: lib.lists.hasPrefix path op.stampPath || lib.lists.hasPrefix op.stampPath path;
          sameTarget = other: (other.target or null) == op.target;
          used =
            other:
            sameTarget other
            && (overlaps (other.path or [ ]) || lib.any (leaf: overlaps leaf.path) (other.leafUnits or [ ]));
          migrated =
            m:
            sameTarget m
            && ((m.params ? path && overlaps m.params.path) || lib.any overlaps (m.params.paths or [ ]));
        in
        !lib.any used operations
        && !lib.any migrated migrations
        && lib.count (other: sameTarget other && overlaps other.stampPath) stamps == 1;

      opIds = map (op: op.id or "") operations;
      duplicateIds = lib.unique (filter (id: lib.count (x: x == id) opIds > 1) opIds);
      sourcesOf =
        id:
        map (op: op.source or "programs.t3.extraOperations") (filter (op: (op.id or "") == id) operations);

      migrations =
        map (m: {
          inherit (m)
            id
            version
            target
            kind
            params
            ;
        }) cfg.migrations
        ++
          lib.optional
            (
              cfg.clientSettings.migrateDenseDefaults
              && !lib.any (m: m.id == "reconcile-dense-defaults") cfg.migrations
            )
            {
              id = "reconcile-dense-defaults";
              version = 1;
              target = "clientSettings";
              kind = "reconcileDenseDefaults";
              params.target = "clientSettings";
            };

      pinned =
        upstreamRuntime != null
        && cfg.runtime.package.outPath == upstreamRuntime.outPath
        && upstreamRuntime.source.repo == facts.sourceRepo
        && upstreamRuntime.source.tag == facts.sourceTag
        && upstreamRuntime.version == facts.runtimeVersion;
      sync =
        if !pinned then
          "unknown"
        else if facts.capabilities.serverClientSettingsSync then
          "supported"
        else
          "unsupported";
      desktopTarget = lib.optionalAttrs cfg.desktop.enable {
        consumer = "desktop";
        deferLocks = [ cfg.desktop.lockPath ];
      };
      declares = target: lib.any (op: (op.target or null) == target) operations;
      syncOptIn = elem "serverClientSettingsSync" (cfg.runtime.requiredFeatures or [ ]);
      serverOnly =
        (cfg.server.enable or false) && !cfg.desktop.enable && !cfg.allowServerOnlyClientSettings;
      validConsumer =
        !serverOnly || (!declares "desktopSettings" && (!declares "clientSettings" || syncOptIn));
      consumerMessage = "programs.t3: clientSettings and desktopSettings are not consumed by a standalone server. Set programs.t3.desktop.enable = true, use server seeds (defaultTheme, defaultAppearance, defaultSidebarRowLayout), or explicitly set programs.t3.allowServerOnlyClientSettings = true to write files only.";
      validFrontend = lib.all (
        op:
        (op.target or null) != "desktopSettings"
        || (op.path or [ ]) == [ ]
        || builtins.head op.path != "customFrontend"
        || op.mode == "default"
      ) operations;
      frontendMessage = "programs.t3.desktopSettings.customFrontend must use default mode so Desktop can recover from a broken frontend.";

      manifestAssertions = [
        (check validConsumer consumerMessage)
        (check validFrontend frontendMessage)
        (check
          (lib.all (
            m:
            if m.kind == "reconcileDenseDefaults" then
              m.id == "reconcile-dense-defaults"
              && m.version == 1
              && m.target == "clientSettings"
              && (m.params.target or null) == m.target
            else
              m.id != "reconcile-dense-defaults"
          ) migrations)
          "programs.t3.migrations: reconcile-dense-defaults is reserved for reconcileDenseDefaults version 1 with target and params.target set to clientSettings"
        )
      ]
      ++ map (
        op:
        check (stampAvailable op) "programs.t3: the timestamp path of ${op.id} overlaps another operation, timestamp or migration"
      ) stamps;

      requiredFeatures = lib.unique (
        (cfg.runtime.requiredFeatures or [ ])
        ++ lib.optional (sync == "supported") "serverClientSettingsSync"
        ++ lib.optional (sensitiveInstances != [ ]) "sensitiveProviderInstances"
        ++ lib.optional (selfTextGenerationInstances != [ ]) "selfTextGeneration"
        ++ lib.optional declaresHiddenOptionValues "hiddenOptionValues"
      );

      assertions =
        concatMap (r: r.assertions) (lib.attrValues providerResults)
        ++ concatMap (r: r.assertions) (lib.attrValues preferenceResults)
        ++ concatMap (r: r.assertions) (lib.attrValues mcpResults)
        ++ concatMap (r: r.assertions) (lib.attrValues themeResults)
        ++ concatMap (slot: roleResults.${slot}.assertions) setRoles
        ++ modelAssertions
        ++ serverFreeform.assertions
        ++ desktopFreeform.assertions
        ++ clientFreeform.assertions
        ++ manifestAssertions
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
        schemaVersion = 2;
        inherit operations migrations;
        capabilities.serverClientSettingsSync = sync;
        targets = targets // {
          desktopSettings = targets.desktopSettings // desktopTarget;
          clientSettings =
            targets.clientSettings
            // desktopTarget
            //
              lib.optionalAttrs
                (
                  !lib.any (
                    op: (op.target or null) == "clientSettings" && (op.path or [ ]) == [ "settings" ]
                  ) operations
                )
                {
                  legacyWrapperKey = "settings";
                };
        };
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
      rawManifest =
        assert lib.all (a: lib.assertMsg a.assertion a.message) manifestAssertions;
        assertManifestSafe manifest;
      hasNonServerTargets =
        compiledThemes != { } || lib.any (op: (op.target or null) != "serverSettings") operations;
    };

  assertManifestSafe = manifest: builtins.seq (secrets.assertNoManifestSecrets manifest) manifest;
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
