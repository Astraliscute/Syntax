(async () => {
  const assertions = [];
  const check = (condition, name) => {
    if (!condition) throw new Error(name);
    assertions.push(name);
  };
  const oldBridge = window.pywebview;
  clearTimeout(pollTimer);
  if (app.polling) await app.polling;
  await preferenceQueue;
  const oldApp = { ...app, catalog: { ...app.catalog }, globalSettings: { ...app.globalSettings } };
  const oldExternalModel = { ...externalModel };
  stopExternalView();
  const rows = Array.from({ length: 5000 }, (_, index) => ({
    id: index.toString(16).padStart(32, '0'), name: `DFIntExample${index}`,
    prefix: 'DFInt', suffix: `Example${index}`, type: 'int', value: String(index),
    enabled: true, missing: false, duplicate: false,
  }));
  const model = {
    settings: { rpc: true, motion: true, snow: true, theme: 'purple', tray: true, startup: true, offset_source: 'theo', LockF: true, auto_update: true, external_enabled: false, stream_proof: false, wallpaper: 'builtin-grid', wallpaper_name: 'Light Grid', wallpaper_tint: true, custom_color: '', menu_opacity: 1 },
    capabilities: { auto_update: true, external: true }, external: { enabled: false, acknowledged: false, running: false, supported: true, players: 0, path: 'external/settings.json' },
    ackToken: '', ackReady: 0,
    calls: {}, preferenceActive: 0, preferenceMaximum: 0, update: { state: 'current' }, startup: { state: 'checking', message: 'Checking for Updates...', completed: 2, total: 4, update_state: 'pending' },
  };
  const presets = [
    { id: 'sample', name: 'Sample', builtin: false, flags: { DFIntExample0: '0' }, controls: { DFIntExample0: { type: 'dropdown', label: 'Example value', options: { Zero: '0', One: '1' } } }, rows: rows.slice(0, 1) },
    { id: 'integer-sample', name: 'Integer sample', builtin: false, flags: { DFIntExample1: '1' }, controls: { DFIntExample1: { type: 'integer', label: 'Example value' } }, rows: rows.slice(1, 2) },
    { id: 'scc-sample', name: 'Built-in sample', builtin: true, flags: { DFIntExample2: '2' }, controls: {}, rows: rows.slice(2, 3) },
    { id: 'black-box', name: 'Black Box JSON Name', builtin: true, flags: { DFIntExample3: '3' }, controls: {}, rows: rows.slice(3, 4) },
  ];
  const packs = [{ id: 'sample', name: 'Large pack', description: 'UI regression fixture', rows }];
  let globalItems = [{ owner: 'UserGameSettings', name: 'QualityLevel', type: 'int', value: '10' }];
  const globalSnapshot = () => ({ ok: true, exists: true, path: 'GlobalBasicSettings_13.xml', owners: ['UserGameSettings'], types: ['bool', 'int', 'float', 'string', 'token'], items: globalItems, error: '' });
  const oldExternal = { settings: window.syntaxExternal?.settings, schema: window.syntaxExternal?.schema };
  window.syntaxExternal.settings = { esp: { enabled: true }, aim: { fov: 90, key: 118 } };
  window.syntaxExternal.schema = [
    { tab: 'visuals', title: 'Visuals', controls: [{ field: 'esp.enabled', label: 'ESP', kind: 'bool' }] },
    { tab: 'combat', pane: 'aim', title: 'Aim', controls: [{ field: 'aim.fov', label: 'FOV', kind: 'number', minimum: 60, maximum: 220, step: 1 }, { field: 'aim.key', label: 'Key', kind: 'key' }] },
    { tab: 'combat', pane: 'trigger', title: 'Trigger', controls: [] },
  ];
  Object.assign(externalModel, { settings: window.syntaxExternal.settings, schema: window.syntaxExternal.schema,
    tab: 'visuals', pane: 'aim', loaded: false, revision: '' });
  const wallpaperSnapshot = () => {
    const suggestions = BUILTIN_WALLPAPERS.map(item => ({ ...item, file: item.id }));
    const chosen = [...suggestions, ...(model.wallpapers || [])].find(item => item.file === model.settings.wallpaper);
    return { ok: true, wallpapers: model.wallpapers || [], suggestions, current: model.settings.wallpaper,
      name: chosen?.name || '', url: chosen?.url || '' };
  };
  const bridge = {
    get_state: async (after, revision, catalogRevision, statusRevision) => ({
      ok: true, version: model.version || 'v2.1', revision: 1, catalog_revision: 1, preset_revision: 1,
      rows: revision === 1 && catalogRevision === 1 ? null : rows,
      status: statusRevision === 1 ? null : { state: 'waiting', revision: 1, flags: {} },
      settings: { ...model.settings }, capabilities: { ...model.capabilities }, external: { ...model.external }, update: { ...model.update }, startup: { ...model.startup },
      dump: { state: 'idle' }, configs: { state: 'bundled' }, logs: [], window_active: true,
    }),
    get_presets: async () => ({ ok: true, items: presets, revision: 1, catalog_revision: 1 }),
    get_community: async () => {
      model.calls.community = (model.calls.community || 0) + 1;
      return { ok: true, items: packs, revision: 1, catalog_revision: 1 };
    },
    get_catalog: async (query = '', page = 0, limit = 60) => {
      const matched = rows.filter(row => row.name.includes(query));
      return { ok: true, items: matched.slice(page * limit, (page + 1) * limit).map(row => ({
        name: row.name, full_name: row.name, clean: row.suffix, type: row.type, value: row.value,
      })), count: rows.length, total: matched.length, page, revision: 1, more: (page + 1) * limit < matched.length };
    },
    apply_flags: async () => {
      model.calls.apply = (model.calls.apply || 0) + 1;
      return { ok: true, queued: true };
    },
    complete_startup: async () => {
      model.startup = { state: 'ready', message: 'Ready', completed: 4, total: 4 };
      return { ok: true };
    },
    show_main_window: async () => {
      model.calls.showMain = (model.calls.showMain || 0) + 1;
      return { ok: true };
    },
    close_window: async () => {
      model.calls.close = (model.calls.close || 0) + 1;
      return { ok: true };
    },
    install_update: async () => {
      model.calls.install = (model.calls.install || 0) + 1;
      model.update = { ...model.update, state: 'downloading', received: 50, size: 100 };
      return { ok: true };
    },
    apply_preset: async (id, overrides) => {
      model.calls.preset = { id, overrides };
      return { ok: true };
    },
    apply_community: async id => {
      model.calls.pack = id;
      return { ok: true };
    },
    begin_external_ack: async () => {
      model.calls.beginAck = (model.calls.beginAck || 0) + 1;
      if (model.external.acknowledged) return { ok: true, acknowledged: true };
      model.ackToken = `smoke-${model.calls.beginAck}`;
      model.ackReady = performance.now() + 10000;
      return { ok: true, acknowledged: false, token: model.ackToken, seconds: 10 };
    },
    cancel_external_ack: async token => {
      model.calls.cancelAck = (model.calls.cancelAck || 0) + 1;
      if (token === model.ackToken) model.ackToken = '';
      return { ok: true };
    },
    confirm_external_ack: async token => {
      model.calls.confirmAck = (model.calls.confirmAck || 0) + 1;
      if (!token || token !== model.ackToken) return { ok: false, error: 'Confirmation expired' };
      if (performance.now() < model.ackReady) return { ok: false, error: 'Wait for the countdown', remaining: Math.ceil((model.ackReady - performance.now()) / 1000) };
      model.external.acknowledged = true;
      model.ackToken = '';
      return { ok: true, acknowledged: true };
    },
    save_preferences: async (rpc, motion, snow, theme, tray, startup, LockF, auto_update, external_enabled, stream_proof = false, wallpaper = null, custom_color = '', menu_opacity = 1, wallpaper_tint = null) => {
      if (wallpaper !== null) throw new Error('Appearance preferences changed the wallpaper argument');
      if (external_enabled && !model.external.acknowledged) return { ok: false, error: 'External confirmation required' };
      model.preferenceActive++;
      model.preferenceMaximum = Math.max(model.preferenceMaximum, model.preferenceActive);
      await Promise.resolve();
      if (model.settings.external_enabled !== external_enabled) Object.assign(model.external, { enabled: external_enabled, running: external_enabled, state: external_enabled ? 'waiting' : '', players: 0 });
      Object.assign(model.settings, { rpc, motion, snow, theme, tray, startup, LockF, external_enabled, stream_proof, custom_color, menu_opacity });
      if (auto_update !== null && auto_update !== undefined) model.settings.auto_update = auto_update;
      if (wallpaper_tint !== null && wallpaper_tint !== undefined) model.settings.wallpaper_tint = wallpaper_tint;
      model.calls.autoUpdatePreference = auto_update;
      model.calls.wallpaperTintPreference = wallpaper_tint;
      model.preferenceActive--;
      return { ok: true };
    },
    list_wallpapers: async () => {
      model.calls.wallpapers = (model.calls.wallpapers || 0) + 1;
      return wallpaperSnapshot();
    },
    import_wallpaper: async (name, data) => {
      const file = 'test-' + (model.wallpapers?.length || 0) + '.png';
      model.wallpapers = [...(model.wallpapers || []).map(item => ({ ...item, selected: false })), { file, name, url: data, selected: true }];
      model.settings.wallpaper = file;
      model.settings.wallpaper_name = name;
      return wallpaperSnapshot();
    },
    select_wallpaper: async file => {
      model.settings.wallpaper = file;
      model.wallpapers = (model.wallpapers || []).map(item => ({ ...item, selected: item.file === file }));
      const result = wallpaperSnapshot();
      model.settings.wallpaper_name = result.name;
      return result;
    },
    get_external_view: async (revision = '', active = true) => {
      model.calls.externalViews = (model.calls.externalViews || 0) + 1;
      model.calls.externalActive = active;
      model.externalSettings ||= structuredClone(window.syntaxExternal.settings);
      model.externalSnapshot ||= {state: 'waiting', message: 'Waiting for Roblox', players: [], selected: 0, explorer: {}, writes: false};
      return {ok: true, revision: 'controls-1', data: {settings: structuredClone(model.externalSettings), schema: window.syntaxExternal.schema, snapshot: model.externalSnapshot}};
    },
    set_external_setting: async (field, value) => {
      (model.calls.externalSettings ||= []).push({field, value});
      const [group, name] = field.split('.');
      if (name) model.externalSettings[group][name] = value;
      else model.externalSettings[group] = value;
      return {ok: true, settings: structuredClone(model.externalSettings)};
    },
    external_command: async (action, values) => {
      (model.calls.externalCommands ||= []).push({action, values});
      return {ok: true, queued: true};
    },
    inspect_flags: async () => ({ ok: true, rows: rows.slice(0, 1) }),
    load_preset_json: async () => ({ ok: true, rows: rows.slice(0, 1), content: '{"DFIntExample0":"0"}', name: 'imported.json' }),
    import_flag_documents: async documents => { model.calls.drop = documents; return { ok: true }; },
    get_global_settings: async () => globalSnapshot(),
    set_global_setting: async (owner, name, type, value, create) => {
      model.calls.global = { owner, name, type, value, create };
      globalItems = globalItems.filter(item => item.owner !== owner || item.name !== name).concat({ owner, name, type, value });
      return globalSnapshot();
    },
    delete_global_setting: async (owner, name) => {
      globalItems = globalItems.filter(item => item.owner !== owner || item.name !== name);
      return globalSnapshot();
    },
  };
  window.pywebview = { api: bridge };
  try {
    {
      const storageDescriptor = Object.getOwnPropertyDescriptor(window, 'localStorage');
      const imageUrl = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFAAI/ScLttAAAAABJRU5ErkJggg==';
      const savedImages = Array.from({ length: 8 }, (_, index) => ({ id: `stored-${index}`, name: `Saved ${index}.png`, url: imageUrl }));
      const savedPrefs = JSON.stringify({ ...browserDefaults, wallpaper: 'stored-7', wallpaper_name: 'Saved 7.png' });
      const savedGallery = JSON.stringify(savedImages);
      const values = new Map([[BROWSER_PREFS_KEY, savedPrefs], [BROWSER_WALL_KEY, savedGallery]]);
      let failedKey = BROWSER_WALL_KEY;
      let failRollback = false;
      let galleryWrites = 0;
      Object.defineProperty(window, 'localStorage', { configurable: true, value: {
        getItem: key => values.get(key) ?? null,
        setItem: (key, value) => {
          if (key === failedKey || key === BROWSER_WALL_KEY && failRollback && ++galleryWrites > 1) throw new DOMException('Storage full', 'QuotaExceededError');
          values.set(key, String(value));
        },
      } });
      try {
        const browser = browserApi();
        check(!Object.hasOwn(browserDefaults, 'synenter') && browser.get_state().settings.synenter === true && !Object.hasOwn(browserPrefs(), 'synenter'), 'browser preview exposes External without persisting a native unlock');
        check(['tray', 'startup', 'auto_update'].every(key => browserDefaults[key] === true), 'browser desktop preferences default on');
        check(browserDefaults.wallpaper_tint === true && browser.get_state().settings.wallpaper_tint === true, 'built-in wallpapers match the menu color by default');
        check(!Object.hasOwn(browserDefaults, 'in_game_ui') && !Object.hasOwn(browser.get_state().settings, 'in_game_ui'), 'removed In-Game UI is absent from browser defaults');
        values.set(BROWSER_PREFS_KEY, JSON.stringify({ tray: false, startup: false, auto_update: false, theme: 'ocean' }));
        const migrated = browser.get_state().settings;
        check(['tray', 'startup', 'auto_update'].every(key => migrated[key] === true) && migrated.theme === 'ocean', 'old browser defaults migrate without changing appearance');
        check(!Object.hasOwn(migrated, 'in_game_ui') && migrated.external_enabled === false, 'legacy browser preferences do not restore the removed menu');
        values.set(BROWSER_PREFS_KEY, JSON.stringify({ desktop_defaults: 1, tray: false, theme: 'ocean', external_enabled: false }));
        const currentMigrated = browser.get_state().settings;
        check(!Object.hasOwn(currentMigrated, 'in_game_ui') && currentMigrated.tray === false && currentMigrated.theme === 'ocean', 'current browser preferences retain appearance and desktop choices');
        failedKey = '';
        check(browser.save_preferences(true, true, true, 'ocean', false, false, true, false, false, false, null, '', 1, false).ok, 'browser desktop preferences can be saved');
        check(['tray', 'startup', 'auto_update'].every(key => browser.get_state().settings[key] === false), 'explicit disabled browser preferences survive reload');
        check(browserApi().get_state().settings.wallpaper_tint === false && JSON.parse(values.get(BROWSER_PREFS_KEY)).wallpaper_tint === false, 'disabled wallpaper tint persists across browser bridge recreation');
        check(!Object.hasOwn(JSON.parse(values.get(BROWSER_PREFS_KEY)), 'in_game_ui'), 'saved browser preferences omit the removed menu');
        check(browser.save_preferences(true, true, true, 'ocean', true, true, true, true, false, false, null, '', 1).ok, 'browser automatic updates can be enabled');
        check(browser.get_state().settings.wallpaper_tint === false, 'legacy preference calls preserve disabled wallpaper tint');
        check(!Object.hasOwn(browser.get_state().settings, 'in_game_ui'), 'unrelated browser saves keep the menu removed');
        browser.save_preferences(true, false, true, 'ocean', true, true, true, null, false, false, null, '', 1);
        check(['tray', 'startup', 'auto_update'].every(key => browser.get_state().settings[key] === true), 'unrelated browser preferences preserve enabled desktop settings');
        values.set(BROWSER_PREFS_KEY, JSON.stringify({ ...browser.get_state().settings, in_game_ui: true }));
        check(!Object.hasOwn(browserApi().get_state().settings, 'in_game_ui'), 'old saved In-Game UI is discarded');
        check(browser.get_state().settings.external_enabled === false && browser.get_state().settings.theme === 'ocean', 'removed menu migration preserves External and appearance');
        check(browser.save_preferences(true, true, true, 'ocean', true, true, true, true, false, false, null, '', 1, true).ok && browserApi().get_state().settings.wallpaper_tint === true, 'wallpaper tint can be enabled and retained');
        check(browser.save_preferences(true, true, true, 'ocean', true, true, true, true, true, true, null, '', 1).ok && browser.get_state().external.enabled && browser.get_state().settings.stream_proof, 'browser preview retains External and Stream Proof switch values');
        check(browser.set_external_setting('esp.enabled', false).ok && browserApi().get_external_view().data.settings.esp.enabled === false, 'browser preview retains External control values across bridge recreation');
        check(!browser.set_external_setting('aim.fov', -1).ok, 'browser preview rejects invalid External values');
        values.set(BROWSER_PREFS_KEY, savedPrefs);
        values.set(BROWSER_WALL_KEY, savedGallery);
        failedKey = BROWSER_WALL_KEY;
        check(!browser.import_wallpaper('new.png', imageUrl).ok && values.get(BROWSER_PREFS_KEY) === savedPrefs && values.get(BROWSER_WALL_KEY) === savedGallery, 'gallery quota failure reports an error and preserves both saved values');
        failedKey = BROWSER_PREFS_KEY;
        check(!browser.import_wallpaper('new.png', imageUrl).ok && values.get(BROWSER_WALL_KEY) === savedGallery && values.get(BROWSER_PREFS_KEY) === savedPrefs, 'failed wallpaper preference save restores the previous gallery');
        failRollback = true;
        const rollbackFailure = browser.import_wallpaper('new.png', imageUrl);
        const retained = browser.list_wallpapers();
        check(!rollbackFailure.ok && retained.current === 'stored-7' && retained.url === imageUrl && retained.wallpapers.some(item => item.file === 'stored-7'), 'failed rollback still retains the active photo at the gallery limit');
        check(!browser.select_wallpaper('builtin-nebula').ok && values.get(BROWSER_PREFS_KEY) === savedPrefs, 'failed wallpaper selection preserves the previous preference');
        check(!browser.save_preferences(true, true, true, 'custom', false, false, true, false, false, false, null, '#12ab34', .75).ok && values.get(BROWSER_PREFS_KEY) === savedPrefs, 'appearance preference storage failures cannot report success');
        failedKey = '';
        failRollback = false;
        const imported = browser.import_wallpaper('new.png', imageUrl);
        check(imported.ok && imported.name === 'new.png' && imported.url === imageUrl && imported.wallpapers.length === 8, 'available browser storage saves and selects an imported photo');
      } finally {
        if (storageDescriptor) Object.defineProperty(window, 'localStorage', storageDescriptor);
        else delete window.localStorage;
      }
    }
    app.ready = false;
    document.getElementById('startup-screen').hidden = false;
    document.getElementById('workspace-shell').hidden = true;
    document.getElementById('workspace-shell').inert = true;
    app.revision = app.catalogRevision = app.presetRevision = app.libraryCatalogRevision = -1;
    app.loaded = true;
    app.page = 'flags';
    delete app.settings.synenter;
    await poll();
    check(!document.getElementById('startup-screen').hidden && document.getElementById('workspace-shell').hidden, 'loading hides the main workspace');
    check(document.getElementById('startup-message').textContent === 'Checking for Updates...', 'loading reports the real check with trailing dots');
    check(document.body.classList.contains('starting') && getComputedStyle(document.querySelector('.titlebar')).display === 'none', 'splash hides the main titlebar');
    check(getComputedStyle(document.body).backgroundColor === 'rgb(21, 17, 27)', 'splash uses the purple-tinted background');
    check(!window.snowfall.enabled && window.snowfall.canvas.width === 1, 'splash allocates no full-window snow canvas');
    model.startup = { state: 'update_failed', message: 'Update Check Failed!', completed: 2, total: 4, update_state: 'error', remaining: 5 };
    model.update = { state: 'error', error: 'Offline' };
    await poll(true);
    check(document.getElementById('startup-message').textContent === 'Update Check Failed!' && document.getElementById('startup-progress').hidden, 'failed check replaces the progress bar');
    check(!document.getElementById('startup-continue').classList.contains('hidden') && getComputedStyle(document.getElementById('startup-continue')).backgroundColor === 'rgb(244, 244, 245)', 'failed check offers the white Continue button');
    for (const remaining of [5, 4, 3, 2, 1]) {
      model.startup.remaining = remaining;
      await poll(true);
      check(document.getElementById('startup-countdown').textContent === `Will continue in ${remaining}s`, `failure countdown reports ${remaining} seconds`);
    }
    check(!app.ready && !model.calls.showMain, 'failure countdown keeps the main window closed');
    model.startup = { state: 'update_available', message: 'Update available', completed: 3, total: 4, update_state: 'available' };
    model.update = { state: 'available', latest: 'v3.0.0', asset: 'Syntax.exe.zip', download: 'https://github.com/Astraliscute/Syntax/releases/download/v3.0.0/Syntax.exe.zip', url: 'https://github.com/Astraliscute/Syntax/releases/tag/v3.0.0' };
    await poll(true);
    check(!document.getElementById('startup-update').classList.contains('hidden') && !document.getElementById('startup-continue').classList.contains('hidden'), 'loading offers update or continue');
    check(document.getElementById('update-panel').hidden && document.getElementById('update-chip').hidden, 'splash keeps the large update panel hidden');
    await actions['startup-update']();
    check(!document.getElementById('startup-progress').hidden && getComputedStyle(document.getElementById('startup-progress'), '::after').animationName === 'startup-slide', 'loading animates the white indicator while downloading');
    check(document.getElementById('update-progress').value === 50, 'update panel shares the real startup progress');
    check(document.getElementById('startup-detail').textContent.includes('Syntax.exe.zip'), 'loading identifies the ZIP package');
    check(document.getElementById('workspace-shell').hidden && document.getElementById('startup-continue').classList.contains('hidden'), 'download keeps startup controls gated');
    model.update = { state: 'error', error: 'Download failed' };
    await poll(true);
    await actions['startup-continue']();
    check(app.ready && document.getElementById('startup-screen').hidden && !document.getElementById('workspace-shell').hidden, 'continue opens the workspace');
    check(model.calls.showMain === 1 && !document.body.classList.contains('starting'), 'ready expands the native window exactly once');
    check(parseFloat(getComputedStyle(document.body).borderRadius) === 8 && parseFloat(getComputedStyle(document.querySelector('.navbtn')).borderRadius) === 7, 'main window and tabs have subtle rounded corners');
    check(document.getElementById('desktop').getAttribute('aria-busy') === 'false' && !document.getElementById('workspace-shell').inert, 'startup releases keyboard access');
    model.update = { state: 'current' };
    await poll(true);
    render();
    const lockedNavigation = document.querySelector('[data-page="external"]');
    check(lockedNavigation.hidden && getComputedStyle(lockedNavigation).display === 'none' && !Object.hasOwn(app.settings, 'synenter'), 'fresh workspace hides External and omits its unlock key');
    switchPage('external');
    check(app.page === 'flags' && !document.querySelector('#external-body,#external-idle'), 'locked External navigation cannot enter its page');
    app.page = 'external';
    render();
    check(app.page === 'flags' && !document.querySelector('[data-external-tab]'), 'manual render cannot expose locked External features');
    await fetchCatalog();
    check(document.querySelectorAll('#flag-rows tr').length === 100, '5,000 flags render only first 100 rows');
    check(document.querySelectorAll('.catalog-row').length < 45, 'catalog DOM stays bounded');
    check(document.title === 'Syntax v2.1', 'version is 2.1');
    check([...document.querySelectorAll('.version')].every(label => label.textContent === 'v2.1'), 'version labels agree on v2.1');
    model.version = 'v2.0';
    await poll(true);
    check(app.version === 'v2.1' && [...document.querySelectorAll('.version')].every(label => label.textContent === 'v2.1'), 'stale saved metadata cannot downgrade UI version labels');
    model.version = 'v2.1';
    check(document.getElementById('update-panel').hidden && document.getElementById('update-chip').hidden, 'current release hides update notification');
    check(document.querySelector('[data-action="apply"]')?.textContent.trim() === 'Apply', 'Apply button is present');
    check(document.querySelector('[data-preference="LockF"]')?.getAttribute('aria-label') === 'Lock FFlags', 'Lock FFlags label is correct');
    check(document.querySelector('[data-action="inject"]') === null, 'Inject control is absent');
    check(document.querySelector('.sidebar .brand') === null, 'duplicate sidebar brand is absent');
    await actions.apply();
    check(model.calls.apply === 1, 'Apply queues one request');
    await savePreferences({ LockF: false });
    check(model.settings.LockF === false, 'manual mode persists');
    await savePreferences({ LockF: true });
    check(model.settings.LockF === true, 'LockF mode persists');

    const input = document.querySelector('input[data-value]');
    input.focus();
    input.value = 'unfinished edit';
    input.classList.add('dirty');
    window.syntaxExternalUnlocked();
    window.syntaxExternalUnlocked();
    check(!lockedNavigation.hidden && app.page === 'flags' && document.activeElement === input && input.value === 'unfinished edit', 'native unlock reveals navigation without replacing the focused FFlags editor');
    check(!model.settings.external_enabled && !app.modal && !model.calls.beginAck, 'unlock notification does not enable External or open consent');
    delete app.settings.synenter;
    syncPreferences();
    app.revision = -1;
    await poll();
    check(document.activeElement === input && input.value === 'unfinished edit', 'poll preserves active edit');
    model.update = { state: 'available', current: '2.1.0', latest: 'v3.0.0', asset: 'Syntax.exe.zip', download: 'https://github.com/Astraliscute/Syntax/releases/download/v3.0.0/Syntax.exe.zip', url: 'https://github.com/Astraliscute/Syntax/releases/tag/v3.0.0' };
    await poll(true);
    check(!document.getElementById('update-panel').hidden && app.page === 'flags', 'update notification appears outside Settings');
    check(document.activeElement === input && input.value === 'unfinished edit', 'update notification never steals an active edit');
    check(document.getElementById('update-from').textContent === 'v2.1' && document.getElementById('update-to').textContent === 'v3.0', 'update panel compares current and new versions');
    const installsBeforeDismiss = model.calls.install;
    actions['update-dismiss']();
    check(document.getElementById('update-panel').hidden && !document.getElementById('update-chip').hidden, 'update panel can be hidden without hiding the badge');
    actions['update-show']();
    check(!document.getElementById('update-panel').hidden && model.calls.install === installsBeforeDismiss, 'reopening progress never starts another download');
    model.update = { ...model.update, state: 'downloading', received: 75, size: 100 };
    window.syntaxUpdate(model.update);
    check(document.getElementById('update-progress').value === 75 && document.getElementById('update-chip-label').textContent.includes('75%'), 'backend push updates main progress immediately');
    check(document.querySelector('[data-update-step="0"]').dataset.status === 'active', 'download stage is highlighted');
    actions['update-dismiss']();
    model.update = { ...model.update, state: 'preparing' };
    window.syntaxUpdate(model.update);
    check(document.getElementById('update-panel').hidden, 'dismissed progress stays hidden between installation stages');
    actions['update-show']();
    check(!document.getElementById('update-progress').hasAttribute('value') && document.querySelector('[data-update-step="0"]').dataset.status === 'done', 'preparation has honest indeterminate progress');
    model.update = { ...model.update, state: 'restarting' };
    window.syntaxUpdate(model.update);
    check(document.getElementById('update-progress').value === 100 && document.querySelector('[data-update-step="2"]').dataset.status === 'active', 'restart stage is visible');
    check(!document.getElementById('update-keep-open').hidden && document.getElementById('update-panel-install').hidden, 'busy updates cannot start duplicate installs');
    model.update = { ...model.update, state: 'error', error: 'Download failed' };
    window.syntaxUpdate(model.update);
    check(!document.getElementById('update-error').hidden && document.getElementById('update-error').textContent === 'Download failed', 'installation errors appear in the main panel');
    check(!document.getElementById('update-panel-check').hidden, 'failed update offers a retry');
    model.update = { state: 'current' };
    await poll(true);
    check(document.getElementById('update-panel').hidden, 'successful recheck closes stale progress');
    input.blur();
    await poll();

    app.page = 'presets';
    await refreshPresets();
    check(document.querySelectorAll('[data-preset]').length === 2, 'saved presets retain their own list');
    check(document.querySelectorAll('[data-preset] [data-control]').length === 2, 'preset controls are retained');
    const dropdown = document.querySelector('select[data-control]');
    dropdown.value = '1';
    model.settings.synenter = true;
    await poll(true);
    window.syntaxExternalUnlocked();
    check(!lockedNavigation.hidden && app.page === 'presets' && document.querySelector('select[data-control]') === dropdown && dropdown.value === '1', 'remote unlock poll and notification preserve preset controls');
    delete app.settings.synenter;
    delete model.settings.synenter;
    syncPreferences();
    document.querySelector('[data-apply="sample"]').click();
    await poll(true);
    check(model.calls.preset?.overrides.DFIntExample0 === '1', 'preset dropdown reaches Apply');
    document.querySelector('input[data-control]').value = '42';
    document.querySelector('[data-apply="integer-sample"]').click();
    await poll(true);
    check(model.calls.preset?.overrides.DFIntExample1 === '42', 'preset integer reaches Apply');
    check(document.querySelector('[data-preset-debloat]') !== null, 'preset Debloat is retained');
    switchPage('scc');
    await refreshPresets();
    check(document.querySelectorAll('[data-preset]').length === 2, 'all JSON presets share their tab');
    check([...document.querySelectorAll('[data-preset] h3')].map(node => node.textContent).join('|') === presets.filter(preset => preset.builtin).map(preset => preset.name).join('|'), 'preset names exactly match JSON');
    check(document.querySelector('[data-community]') === null, 'repository presets exclude community actions');

    app.page = 'community';
    await refreshCommunity();
    const card = document.querySelector('.presetcard');
    const calls = model.calls.community;
    const started = performance.now();
    for (let index = 0; index < 30; index++) await poll();
    const idlePollMs = performance.now() - started;
    check(model.calls.community === calls, 'unchanged community is not fetched again');
    check(document.querySelector('.presetcard') === card, 'unchanged community DOM is retained');
    check(document.querySelectorAll('.preset-fflag').length === 5, 'large pack preview limited to five rows');
    check(!content.textContent.includes(packs[0].description), 'community descriptions are omitted');
    check(document.querySelector('[data-preset]') === null, 'community excludes repository entries');
    document.querySelector('[data-community="sample"]').click();
    await poll(true);
    check(model.calls.pack === 'sample', 'community pack Apply is retained');
    switchPage('global-settings');
    await refreshGlobalSettings();
    check(document.querySelector('[data-global-name="QualityLevel"]') !== null, 'GlobalSettings values are listed');
    const globalValue = document.querySelector('[data-global-value]');
    globalValue.value = '11';
    globalValue.dispatchEvent(new Event('change', { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 0));
    check(model.calls.global?.value === '11', 'GlobalSettings values can be edited');
    switchPage('settings');
    check(['snow', 'motion', 'rpc', 'tray', 'startup', 'auto_update', 'stream_proof'].every(key => document.querySelector(`[data-preference="${key}"]`)), 'remaining settings switches are retained');
    check(!document.querySelector('[data-preference="in_game_ui"]'), 'In-Game UI control is removed');
    check(!document.querySelector('[data-preference="external_enabled"]') && !content.textContent.includes('Enable External'), 'Settings removes the old Enable External switch');
    check(parseFloat(getComputedStyle(document.querySelector('.card')).borderRadius) >= 10, 'cards use increased corner radii');
    check(document.querySelector('#theme-select')?.options.length === 8, 'seven themes plus custom are available');
    check(document.querySelector('#theme-select option[value="custom"]')?.textContent === 'Custom', 'custom theme is listed');
    check(document.querySelector('#theme-select option[value="dark"]')?.textContent === 'Dark', 'Dark theme is listed');
    check(['wallpaper-grid', 'custom-color', 'menu-opacity'].every(id => document.getElementById(id)), 'Customize controls are present');
    const wallpaperTint = document.querySelector('[data-preference="wallpaper_tint"]');
    check(wallpaperTint?.getAttribute('aria-label') === 'Match menu color' && wallpaperTint.getAttribute('aria-checked') === 'true' && wallpaperTint.closest('.customize-card'), 'Customize exposes Match menu color enabled by default');
    await loadWallpapers();
    check(document.getElementById('menu-opacity-value').textContent === '1.00', 'window opacity defaults to 1.00');
    check([...document.querySelectorAll('#wallpaper-grid .wallpaper-item span')].map(item => item.textContent).join('|') === 'Purple Nebula|Lavender Aurora|Light Grid|Purple Peaks|Soft Bokeh', 'five built-in wallpapers have English names');
    check(document.querySelector('#wallpaper-grid .selected')?.dataset.wallpaper === 'builtin-grid', 'Light Grid is the default wallpaper');
    const builtinImages = [...document.querySelectorAll('#wallpaper-grid .wallpaper-item[data-builtin="true"] img')];
    const builtinSources = builtinImages.map(image => image.src);
    const wallpaperLayer = document.getElementById('wallpaper');
    const originalBackground = wallpaperLayer.style.backgroundImage;
    await savePreferences({ theme: 'ocean' });
    const oceanFilter = getComputedStyle(wallpaperLayer).filter;
    check(oceanFilter !== 'none' && builtinImages.length === 5 && builtinImages.every(image => getComputedStyle(image).filter === oceanFilter), 'theme changes tint the selected built-in background and all five previews');
    await savePreferences({ theme: 'custom', custom_color: '#12ab34' });
    const customFilter = getComputedStyle(wallpaperLayer).filter;
    check(customFilter !== 'none' && customFilter !== oceanFilter && builtinImages.every(image => getComputedStyle(image).filter === customFilter), 'custom menu colors update built-in wallpaper tint');
    wallpaperTint.click();
    await preferenceQueue;
    check(model.settings.wallpaper_tint === false && model.calls.wallpaperTintPreference === false && wallpaperTint.getAttribute('aria-checked') === 'false', 'Match menu color saves the explicit off preference');
    check(getComputedStyle(wallpaperLayer).filter === 'none' && builtinImages.every(image => getComputedStyle(image).filter === 'none'), 'turning tint off restores original built-in colors');
    await savePreferences({ theme: 'forest' });
    await loadWallpapers();
    check(!model.settings.wallpaper_tint && getComputedStyle(wallpaperLayer).filter === 'none', 'unrelated appearance saves preserve disabled tint');
    check(builtinImages.every((image, index) => image === document.querySelectorAll('#wallpaper-grid img')[index] && image.src === builtinSources[index]) && wallpaperLayer.style.backgroundImage === originalBackground, 'theme and tint changes retain wallpaper sources and the same preview images');
    wallpaperTint.click();
    await preferenceQueue;
    check(model.settings.wallpaper_tint && getComputedStyle(wallpaperLayer).filter !== 'none', 'Match menu color can be enabled again');
    await savePreferences({ theme: 'purple', custom_color: '' });
    check(!document.getElementById('wallpaper-name') && !content.textContent.includes('Current:'), 'Customize omits the current wallpaper caption');
    const appearance = [...document.querySelectorAll('.card')].find(card => card.querySelector('h2')?.textContent === 'Appearance');
    check(appearance.parentElement.classList.contains('settings-column') && Math.abs(appearance.nextElementSibling.getBoundingClientRect().top - appearance.getBoundingClientRect().bottom - 16) < 1, 'cards flow directly below Appearance without a stretched grid row');
    const saved = await bridge.import_wallpaper('test-wallpaper.png', 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFAAI/ScLttAAAAABJRU5ErkJggg==');
    await loadWallpapers(true);
    check(saved.ok && document.querySelectorAll('#wallpaper-grid .wallpaper-item.selected').length === 1, 'saved wallpaper shows as selected');
    check(document.body.dataset.wallpaper === 'true' && document.getElementById('wallpaper').style.backgroundImage.includes('data:image/png'), 'selected wallpaper is applied behind the interface');
    const uploadedImage = document.querySelector('.wallpaper-item[data-builtin="false"] img');
    const uploadedSource = uploadedImage.src;
    await savePreferences({ theme: 'custom', custom_color: '#4d9be0' });
    check(model.settings.theme === 'custom' && model.settings.custom_color === '#4d9be0' && document.body.dataset.custom === 'true', 'custom color persists and activates custom theme');
    check(model.settings.wallpaper === saved.current, 'color changes preserve the selected wallpaper');
    check(getComputedStyle(wallpaperLayer).filter === 'none' && getComputedStyle(uploadedImage).filter === 'none' && uploadedImage.src === uploadedSource, 'uploaded wallpapers and their previews retain original colors with tint enabled');
    check(getComputedStyle(document.body).getPropertyValue('--bg').trim() !== '#16151a', 'custom color tints the main window palette');
    const wallpaperCalls = model.calls.wallpapers;
    await loadWallpapers();
    check(model.calls.wallpapers === wallpaperCalls, 'unchanged wallpaper gallery stays cached');
    check(!document.querySelector('.color-swatch, .color-preview, [data-custom-color]') && document.querySelectorAll('.colorrow input').length === 2, 'Menu color contains only the native picker and hex field');
    const hexInput = document.getElementById('custom-color-hex');
    hexInput.value = '#12ab34';
    hexInput.dispatchEvent(new Event('input', { bubbles: true }));
    const themeSelect = document.getElementById('theme-select');
    themeSelect.value = 'purple';
    themeSelect.dispatchEvent(new Event('change', { bubbles: true }));
    await preferenceQueue;
    await new Promise(resolve => setTimeout(resolve, 260));
    check(model.settings.theme === 'purple' && document.querySelector('.titlelogo').dataset.logoTheme === 'purple', 'switching to Purple cancels a pending custom hex save');
    check(hexInput.value === '#b09bc9' && document.getElementById('custom-color').value === '#b09bc9', 'Purple resets both color controls to its actual color');
    const colorInput = document.getElementById('custom-color');
    colorInput.value = '#4d9be0';
    colorInput.dispatchEvent(new Event('input', { bubbles: true }));
    colorInput.dispatchEvent(new Event('change', { bubbles: true }));
    await preferenceQueue;
    check(!colorTimer && model.settings.custom_color === '#4d9be0' && document.querySelector('.titlelogo').dataset.logoTheme === 'custom:#4d9be0', 'native color picker commits the exact logo color without a stale timer');
    hexInput.value = '#12ab34';
    hexInput.dispatchEvent(new Event('input', { bubbles: true }));
    hexInput.value = '#12ab3';
    hexInput.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 260));
    check(!colorTimer && model.settings.custom_color === '#4d9be0', 'incomplete hex input cancels the previous pending color');
    colorInput.value = '#12ab34';
    colorInput.dispatchEvent(new Event('input', { bubbles: true }));
    document.getElementById('menu-opacity').focus();
    syncCustomize();
    check(hexInput.value === '#12ab34', 'polling retains the color waiting to be saved');
    await actions.close();
    check(model.calls.close === 1 && model.settings.custom_color === '#12ab34' && !colorTimer, 'closing flushes the pending native picker color');
    document.querySelector('.titlelogo').src = window.syntaxLogos.purple;
    updateEffects();
    check(document.querySelector('.titlelogo').src === tintedLogo('#12ab34'), 'a completed tint replaces a stale fallback logo with the same color key');
    await savePreferences({ theme: 'custom', custom_color: '#4d9be0' });
    const opacity = document.getElementById('menu-opacity');
    opacity.value = '0.75';
    opacity.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 220));
    check(model.settings.menu_opacity === 0.75 && document.getElementById('menu-opacity-value').textContent === '0.75', 'window opacity saves and displays');
    check(model.settings.custom_color === '#4d9be0', 'opacity changes preserve the custom color');
    {
      const persistOpacity = bridge.save_preferences;
      const writes = [];
      let releaseFirst;
      let enteredFirst;
      const gate = new Promise(resolve => { releaseFirst = resolve; });
      const started = new Promise(resolve => { enteredFirst = resolve; });
      bridge.save_preferences = async (...args) => {
        writes.push(args[12]);
        if (writes.length === 1) { enteredFirst(); await gate; }
        return persistOpacity(...args);
      };
      try {
        const first = savePreferences({ menu_opacity: .75 });
        await started;
        for (const value of ['0.74', '0.75']) {
          opacity.value = value;
          opacity.dispatchEvent(new Event('input', { bubbles: true }));
        }
        releaseFirst();
        await first;
        check(opacityTimer && pendingOpacity === .75 && pendingPreferences.menu_opacity === undefined, 'new opacity input survives cleanup of an equal in-flight value');
        await actions.close();
        check(writes.length === 2 && writes.every(value => value === .75) && model.settings.menu_opacity === .75, 'closing after an equal-value opacity race saves 0.75 instead of the default');
      } finally {
        releaseFirst();
        bridge.save_preferences = persistOpacity;
      }
    }
    await pickWallpaper('');
    check(!model.settings.wallpaper && document.body.dataset.wallpaper === 'false' && !document.getElementById('wallpaper').style.backgroundImage, 'wallpaper can be removed without deleting saved photos');
    await pickWallpaper(saved.current);
    check(model.settings.wallpaper === saved.current && document.querySelector('#wallpaper-grid .selected')?.textContent.includes('test-wallpaper.png'), 'saved wallpaper can be selected again');
    await savePreferences({ theme: 'purple', custom_color: '' });
    switchPage('flags');
    switchPage('settings');
    check(!document.querySelector('[data-preference="in_game_ui"]'), 'returning to Settings does not restore the removed menu');
    const externalNavigation = document.querySelector('[data-page="external"]');
    check(externalNavigation.hidden && getComputedStyle(externalNavigation).display === 'none' && externalNavigation.previousElementSibling.dataset.page === 'browse', 'locked External navigation stays hidden under Browse FFlags');
    const settingsEditor = document.getElementById('custom-color-hex');
    settingsEditor.focus();
    settingsEditor.value = '#12ab3';
    model.settings.synenter = true;
    await poll(true);
    window.syntaxExternalUnlocked();
    check(!externalNavigation.hidden && getComputedStyle(externalNavigation).display !== 'none' && app.page === 'settings' && document.activeElement === settingsEditor && settingsEditor.value === '#12ab3', 'remote unlock reveals External while preserving the current Settings editor');
    check(!document.querySelector('[data-action="external-toggle"],[data-action="external-enable"]') && !model.calls.beginAck, 'unlocked Settings adds no External buttons or consent dialog');
    check(document.querySelector('[data-preference="stream_proof"]').getAttribute('aria-checked') === 'false', 'Stream Proof defaults off');
    await savePreferences({ stream_proof: true });
    check(model.settings.stream_proof && document.querySelector('[data-preference="stream_proof"]').getAttribute('aria-checked') === 'true', 'Stream Proof enables and reflects saved state');
    await savePreferences({ stream_proof: false });
    check(document.querySelector('[data-preference="auto_update"]').getAttribute('aria-checked') === 'true', 'automatic updates are enabled by default');
    externalNavigation.click();
    check(app.page === 'external' && document.getElementById('external-idle')?.textContent === 'Opening External…' && document.getElementById('external-idle')?.getAttribute('aria-busy') === 'true', 'External navigation shows its real pending enable state');
    check(!document.querySelector('[data-action="external-disable"], [data-external-field]') && externalView === null, 'disabled External page does not start feature controls or viewer polling');
    check(!(await savePreferences({ external_enabled: true })).ok && !model.settings.external_enabled, 'direct preference saves cannot bypass External consent');
    await new Promise(resolve => setTimeout(resolve, 0));
    check(!!app.externalAck && !document.getElementById('modal-back').classList.contains('hidden'), 'External navigation opens a main-program confirmation dialog');
    check(document.getElementById('external-ack-notice').textContent === 'Do you acknowledge that external features can be detected and that Syntax bears no responsibility if account is banned.', 'External acknowledgement wording is exact');
    check([...document.querySelectorAll('#modal button')].map(button => button.textContent.trim()).join('|') === 'No|Yes', 'confirmation contains only No and Yes buttons');
    check(document.querySelector('#modal [data-action="modal-save"]').disabled, 'Yes is disabled during the ten-second countdown');
    check(document.getElementById('modal').getAttribute('aria-describedby') === 'external-ack-notice', 'confirmation is accessible from the main modal');
    const refusedToken = app.externalAck.token;
    const confirmedBefore = model.calls.confirmAck || 0;
    await saveModal();
    check((model.calls.confirmAck || 0) === confirmedBefore && !model.settings.external_enabled, 'disabled Yes never calls the acceptance API');
    check(!(await bridge.confirm_external_ack(refusedToken)).ok && !model.external.acknowledged, 'backend independently rejects early acceptance');
    const challengesBefore = model.calls.beginAck;
    await enableExternal();
    check(model.calls.beginAck === challengesBefore, 'an open confirmation cannot start duplicate challenges');
    document.querySelector('#modal [data-action="modal-close"]').click();
    check(!app.externalAck && !model.external.acknowledged && !model.settings.external_enabled, 'No leaves External disabled and cancels acceptance');
    check(!(await bridge.confirm_external_ack(refusedToken)).ok, 'cancelled consent tokens cannot be replayed');
    const cancelledChallenges = model.calls.beginAck;
    await poll(true);
    render();
    window.syntaxExternalUnlocked();
    check(!app.modal && model.calls.beginAck === cancelledChallenges && document.getElementById('external-idle').textContent === 'External is off', 'polling, rendering and notifications never reopen cancelled consent');
    externalNavigation.click();
    await new Promise(resolve => setTimeout(resolve, 0));
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    check(!app.externalAck && !model.external.acknowledged, 'Escape cancels confirmation without accepting');
    const beginAck = bridge.begin_external_ack;
    let finishChallenge;
    bridge.begin_external_ack = () => new Promise(resolve => { finishChallenge = resolve; });
    const pendingChallenge = enableExternal();
    showModal('Current dialog', '', async () => ({ ok: true }));
    finishChallenge({ ok: true, acknowledged: false, token: 'late-challenge', seconds: 10 });
    await pendingChallenge;
    check(document.getElementById('modal-title').textContent === 'Current dialog' && !app.externalAck, 'delayed consent responses never replace another dialog');
    bridge.begin_external_ack = beginAck;
    closeModal();
    const consentStarted = performance.now();
    await enableExternal();
    const acceptedToken = app.externalAck.token;
    await new Promise((resolve, reject) => {
      const ready = () => {
        if (!document.querySelector('#modal [data-action="modal-save"]').disabled) return resolve();
        if (performance.now() - consentStarted > 15000) return reject(new Error('Consent countdown timed out'));
         setTimeout(ready, 25);
      };
      ready();
    });
    updateExternalAck();
    check(performance.now() - consentStarted >= 10000 && !document.querySelector('#modal [data-action="modal-save"]').disabled, 'Yes unlocks only after ten real seconds');
    check(document.getElementById('external-ack-progress').value === 10, 'countdown progress completes honestly');
    const persistPreferences = bridge.save_preferences;
    bridge.save_preferences = async (...args) => args[8] ? { ok: false, error: 'Preference storage unavailable' } : persistPreferences(...args);
    await saveModal();
    check(model.external.acknowledged && !model.settings.external_enabled && !!app.modal, 'failed enabling retains acceptance without falsely enabling External');
    check(!app.externalAck.busy && !document.querySelector('#modal [data-action="modal-save"]').disabled, 'failed enabling remains retryable in the same dialog');
    const acceptedConfirmations = model.calls.confirmAck;
    let finishEnabling;
    let enteredEnabling;
    const enablingStarted = new Promise(resolve => { enteredEnabling = resolve; });
    bridge.save_preferences = (...args) => args[8] ? new Promise(resolve => {
      finishEnabling = async () => resolve(await persistPreferences(...args));
      enteredEnabling();
    }) : persistPreferences(...args);
    const pendingEnabling = saveModal();
    await enablingStarted;
    updateExternalAck();
    check(app.externalAck.busy && document.querySelector('#modal [data-action="modal-save"]').disabled, 'Yes stays disabled until preference persistence finishes');
    await saveModal();
    check(model.calls.confirmAck === acceptedConfirmations, 'retry uses saved acceptance instead of replaying its single-use token');
    const currentGetState = bridge.get_state;
    let releaseEnabledPoll;
    bridge.get_state = (...args) => new Promise(resolve => { releaseEnabledPoll = async () => resolve(await currentGetState(...args)); });
    await finishEnabling();
    await new Promise(resolve => setTimeout(resolve, 0));
    check(app.external.enabled && document.querySelector('[data-external-tab]') && !document.querySelector('[data-action="external-disable"],[data-action="external-enable"]') && !externalNavigation.hidden,
      'Yes updates the External page before a slow state poll finishes');
    bridge.get_state = currentGetState;
    await releaseEnabledPoll();
    await pendingEnabling;
    bridge.save_preferences = persistPreferences;
    check(model.settings.auto_update && model.settings.external_enabled && model.external.acknowledged, 'Yes persists acceptance and enables External');
    check(!document.querySelector('[data-preference="in_game_ui"]'), 'External enabling does not restore the removed menu');
    check(document.querySelector('[data-external-tab]') && !document.querySelector('[data-action="external-disable"],[data-action="external-enable"]'), 'enabled External page exposes feature controls without a Disable button');
    check(!externalNavigation.hidden && externalNavigation.previousElementSibling.dataset.page === 'browse', 'External navigation stays under Browse FFlags after Yes');
    switchPage('external');
    await new Promise(resolve => setTimeout(resolve, 250));
    check(app.page === 'external' && model.calls.externalViews > 0 && !document.querySelector('#external-body canvas'), 'External uses Syntax HTML controls without a DearPyGui image');
    check([...document.querySelectorAll('[data-external-tab]')].map(tab => tab.textContent).join('|') === 'Visuals|Combat|World|Players|Lua VM|Explorer', 'Lua VM is immediately before the final External tab');
    const espToggle = document.querySelector('[data-external-field="esp.enabled"]');
    espToggle.click();
    await new Promise(resolve => setTimeout(resolve, 200));
    check(model.externalSettings.esp.enabled === false && espToggle.getAttribute('aria-checked') === 'false', 'HTML toggles save shared External settings');
    document.querySelector('[data-external-tab="combat"]').click();
    check([...document.querySelectorAll('[data-external-pane]')].map(tab => tab.textContent).join('|') === 'Aim|Trigger', 'Combat preserves Aim and Trigger order');
    const fovInput = document.querySelector('input[type="number"][data-external-field="aim.fov"]');
    for (const value of [170, 180, 210]) { fovInput.value = String(value); fovInput.dispatchEvent(new Event('input', {bubbles: true})); }
    await new Promise(resolve => setTimeout(resolve, 200));
    check(model.calls.externalSettings.filter(item => item.field === 'aim.fov').length === 1 && model.externalSettings.aim.fov === 210, 'HTML sliders combine rapid input into one settings write');
    document.querySelector('[data-external-key="aim.key"]').click();
    document.dispatchEvent(new KeyboardEvent('keydown', {key: 'F6', keyCode: 117, bubbles: true, cancelable: true}));
    await new Promise(resolve => setTimeout(resolve, 200));
    check(model.externalSettings.aim.key === 117, 'HTML activation binding saves the actual key');
    document.querySelector('[data-external-command="refresh"]').click();
    await new Promise(resolve => setTimeout(resolve, 0));
    check(model.calls.externalCommands.some(item => item.action === 'refresh') && !document.querySelector('[data-external-command="menu"]'), 'External refreshes from its tab without native menu controls');
    window.syntaxWindowActive(false);
    await Promise.resolve();
    check(externalView === null && model.calls.externalActive === false, 'hiding Syntax stops External state polling');
    const hiddenViews = model.calls.externalViews;
    updateEffects();
    check(model.calls.externalViews === hiddenViews, 'repeated hidden state sends no extra requests');
    window.syntaxWindowActive(true);
    await new Promise(resolve => setTimeout(resolve, 150));
    check(externalView !== null && model.calls.externalActive === true, 'restoring Syntax resumes External state updates');
    check(document.querySelector('input[type="number"][data-external-field="aim.fov"]') === fovInput, 'state updates retain the same HTML controls');
    document.querySelector('[data-external-tab="players"]').click();
    check(document.getElementById('external-players').textContent.includes('Waiting for Roblox players'), 'HTML Players has an honest empty state');
    document.querySelector('[data-external-tab="explorer"]').click();
    check(document.getElementById('external-tree').textContent.includes('Waiting for DataModel'), 'HTML Explorer has an honest empty state');
    check(!document.querySelector('[data-external-tab="settings"]') && !document.querySelector('[data-external-field="background_opacity"]'), 'External feature tabs omit separate window appearance settings');
    check(!app.modal && !app.externalAck, 'acceptance closes the dialog and stops its countdown');
    check(!(await bridge.confirm_external_ack(acceptedToken)).ok, 'accepted tokens are single-use');
    check(document.getElementById('external-live-status').textContent === 'Waiting for Roblox' && model.external.players === 0 && model.externalSnapshot.players.length === 0, 'no-game External live state contains no invented players');
    model.external = { ...model.external, enabled: true, running: true, state: 'ready', message: 'Roblox connected', players: 12 };
    model.externalSnapshot = { ...model.externalSnapshot, state: 'ready', message: 'Roblox connected' };
    await poll(true);
    stopExternalView();
    startExternalView();
    await new Promise(resolve => setTimeout(resolve, 0));
    check(document.getElementById('external-live-status').textContent === 'Roblox connected', 'External page displays the connected viewer status');
    model.external = { ...model.external, state: 'error', message: 'Offsets unavailable for version-test', players: 0 };
    model.externalSnapshot = { ...model.externalSnapshot, state: 'error', message: 'Offsets unavailable for version-test', version: 'version-0123456789abcdef' };
    await poll(true);
    stopExternalView();
    startExternalView();
    await new Promise(resolve => setTimeout(resolve, 0));
    check(document.getElementById('external-live-status').textContent === 'Offsets unavailable for version-test' && document.getElementById('external-live-version').textContent === 'version-0123456789abcdef', 'External shows the actual offset failure and detected version');
    switchPage('settings');
    await new Promise(resolve => setTimeout(resolve, 0));
    check(externalView === null && model.calls.externalActive === false, 'leaving External stops state polling');
    check(!content.textContent.includes('Memory writes start disabled') && !content.textContent.includes('Version'), 'settings omit disabled-write and redundant-version captions');
    check(!document.querySelector('[data-preference="in_game_ui"]') && model.settings.external_enabled, 'External remains available through the program');
    await savePreferences({ auto_update: false });
    switchPage('external');
    await savePreferences({ external_enabled: false });
    await poll(true);
    check(!model.settings.auto_update && !model.settings.external_enabled, 'both background features can be disabled');
    check((await bridge.get_state()).settings.external_enabled === false, 'saving External off persists its preference');
    check(app.page === 'flags' && content.querySelector('h1')?.textContent === 'FFlags' && !document.querySelector('[data-action="external-enable"],[data-action="external-disable"]'), 'saving External off returns to FFlags without adding an enable button');
    check(externalView === null && model.calls.externalActive === false, 'disabling External stops viewer polling');
    switchPage('flags');
    externalNavigation.click();
    check(app.page === 'external' && !externalNavigation.hidden && getComputedStyle(externalNavigation).display !== 'none' && document.getElementById('external-idle')?.textContent === 'Opening External…', 'disabled External stays unlocked and starts enabling on explicit navigation');
    const savedChallenges = model.calls.beginAck;
    await preferenceQueue;
    check(model.settings.external_enabled && model.calls.beginAck === savedChallenges && !app.modal, 'saved acceptance skips repeated confirmation dialogs');
    check(document.querySelector('[data-external-tab]') && !document.querySelector('[data-action="external-disable"]'), 're-enabling External restores its controls without a Disable button');
    await savePreferences({ external_enabled: false });
    check(!model.settings.external_enabled && !model.external.enabled, 'disabling External stops its features');
    switchPage('settings');
    check(!document.querySelector('[data-preference="in_game_ui"]'), 'Settings keeps the removed menu absent after External is disabled');
    check(['tray', 'startup'].every(key => document.querySelector(`[data-preference="${key}"]`).getAttribute('aria-checked') === 'true'), 'tray and startup default on');
    await savePreferences({ auto_update: true });
    model.capabilities.auto_update = false;
    await poll(true);
    await savePreferences({ theme: 'ocean' });
    check(model.settings.auto_update === true && model.calls.autoUpdatePreference === true, 'appearance saves preserve the automatic update preference before packaging');
    check(!document.querySelector('[data-preference="auto_update"]').disabled, 'automatic update preference is editable before packaging');
    await savePreferences({ auto_update: false });
    check(!model.settings.auto_update, 'automatic updates can be disabled before packaging');
    document.querySelector('[data-preference="auto_update"]').click();
    await preferenceQueue;
    check(model.settings.auto_update && document.querySelector('[data-preference="auto_update"]').getAttribute('aria-checked') === 'true', 'automatic updates can be enabled before packaging');
    model.capabilities.auto_update = true;
    await savePreferences({ theme: 'purple', auto_update: false });
    check(document.querySelector('#offset-source')?.options.length === 2, 'both offset sources are retained');
    check(['dump-offsets', 'dump-cancel', 'sync', 'validate', 'updates', 'configs-refresh'].every(key => document.querySelector(`[data-action="${key}"]`)), 'offset and update actions are retained');
    check(document.getElementById('update-install').classList.contains('hidden'), 'no update button when current');
    model.update = { state: 'available', latest: 'v3.0.0', asset: 'Syntax.exe.zip', download: 'https://github.com/Astraliscute/Syntax/releases/download/v3.0.0/Syntax.exe.zip', url: 'https://github.com/Astraliscute/Syntax/releases/tag/v3.0.0' };
    await poll(true);
    check(!document.getElementById('update-install').classList.contains('hidden'), 'Syntax.exe.zip update can be installed');
    check(!document.getElementById('update-panel-install').hidden, 'main update panel offers the same installer');
    const installed = model.calls.install || 0;
    await actions['update-install']();
    check(model.calls.install === installed + 1 && document.getElementById('release-status').textContent.includes('50%'), 'update download progress is displayed');
    check(document.getElementById('release-status').textContent.includes('Syntax.exe.zip'), 'update status identifies the ZIP package');
    model.update = { state: 'missing_asset', latest: 'Release1.1', error: 'Syntax.exe.zip missing', url: 'https://github.com/Astraliscute/Syntax/releases/tag/Release1.1' };
    await poll(true);
    check(document.getElementById('update-install').classList.contains('hidden') && document.getElementById('release-status').textContent.includes('Syntax.exe.zip missing'), 'missing asset cannot be installed');
    check(document.getElementById('update-panel-install').hidden && !document.getElementById('update-error').hidden, 'missing ZIP is explained without an unsafe install action');
    model.update = { state: 'current' };
    await poll(true);
    switchPage('credits');
    check(content.textContent.includes('wjl7') && content.textContent.includes('offp001'), 'contributor credits are retained');
    check([...document.querySelectorAll('.credit')].some(row => row.querySelector('strong')?.textContent === 'Syscall' && row.querySelector('small')?.textContent === 'Local Dumper'), 'Syscall has Local Dumper credit');
    const discordIcons = [...document.querySelectorAll('[data-action="discord"] svg')];
    check(discordIcons.length === 2 && discordIcons.every(svg => svg.classList.contains('discord-icon') && getComputedStyle(svg).stroke === 'none'), 'Discord uses filled brand icons');
    check(document.querySelector('[data-page="community"] svg path').getAttribute('d') !== paths.discord, 'community has a separate icon');
    check([...document.querySelectorAll('.titlelogo, .about img')].every(image => image.src === window.syntaxLogos.purple), 'all app logos follow the theme');
    switchPage('logs');
    check(document.querySelector('[data-action="copy-logs"]') && document.querySelector('[data-action="clear-logs"]'), 'log actions are retained');

    await Promise.all([savePreferences({ snow: false }), savePreferences({ motion: false }), savePreferences({ theme: 'ocean' })]);
    check(!model.settings.snow && !model.settings.motion && model.settings.theme === 'ocean', 'simultaneous preference changes all persist');
    check(model.preferenceMaximum === 1, 'preference writes are serialized');

    newPresetModal();
    await importPresetJson();
    check(app.draft.rows.length === 1 && document.getElementById('preset-name').value === 'imported', 'preset JSON files can be imported');
    closeModal();

    const transfer = new DataTransfer();
    transfer.items.add(new File(['{"DFIntDropped":"1"}'], 'dropped.json', { type: 'application/json' }));
    document.dispatchEvent(new DragEvent('drop', { dataTransfer: transfer, bubbles: true, cancelable: true }));
    await new Promise(resolve => setTimeout(resolve, 100));
    check(model.calls.drop?.[0]?.name === 'dropped.json', 'FFlag JSON supports drag and drop');
    check(!document.getElementById('drop-overlay').classList.contains('active'), 'drop overlay closes after import');
    const imports = model.calls.drop;
    const invalidTransfer = new DataTransfer();
    invalidTransfer.items.add(new File(['not JSON'], 'rejected.txt', { type: 'text/plain' }));
    document.dispatchEvent(new DragEvent('drop', { dataTransfer: invalidTransfer, bubbles: true, cancelable: true }));
    await new Promise(resolve => setTimeout(resolve, 0));
    check(model.calls.drop === imports, 'non-JSON drops never reach the bridge');

    newPresetModal();
    app.draft.rows = rows;
    renderDraftEditor();
    check(app.draft.mode === 'json' && document.querySelectorAll('.draft-row').length === 0, 'large draft uses JSON without thousands of inputs');
    closeModal();

    newPresetModal();
    document.getElementById('draft-new-name').value = 'DFIntExample0';
    document.getElementById('draft-new-value').value = '2';
    let finishInspection;
    bridge.inspect_flags = () => new Promise(resolve => { finishInspection = resolve; });
    const pendingAdd = addDraftRow();
    closeModal();
    finishInspection({ ok: true, rows: rows.slice(0, 1) });
    await pendingAdd;
    check(app.draft === null, 'closed draft ignores delayed validation');

    newPresetModal();
    let finishValidation, validationCalls = 0;
    bridge.inspect_flags = () => {
      validationCalls++;
      return new Promise(resolve => { finishValidation = resolve; });
    };
    const validations = [validateDraft(), validateDraft(), validateDraft()];
    check(validationCalls === 1, 'draft validation has only one in-flight bridge request');
    closeModal();
    finishValidation({ ok: true, rows: rows.slice(0, 1) });
    await Promise.all(validations);

    let finishSave;
    showModal('Pending save', '', () => new Promise(resolve => { finishSave = resolve; }));
    const pendingSave = saveModal();
    closeModal();
    showModal('Current modal', '', async () => ({ ok: true }));
    finishSave({ ok: true });
    await pendingSave;
    check(document.getElementById('modal-title').textContent === 'Current modal', 'old save response does not close new modal');
    closeModal();

    const themeColors = new Set();
    const logoSources = new Set();
    check(themeNames.length === 7 && Object.keys(window.syntaxLogoColors).length > 7 && themeNames.every(theme => /^#[a-f0-9]{6}$/i.test(window.syntaxLogoColors[theme])) && Object.keys(window.syntaxLogos).every(theme => themeNames.includes(theme)), 'available logo colors include all themes while generated logos contain only requested built-in palettes');
    for (const theme of ['purple', 'dark', 'midnight', 'ocean', 'forest', 'rose', 'amber']) {
      app.settings.theme = theme;
      updateEffects();
      check((document.body.dataset.theme || 'purple') === theme, `theme ${theme} applies`);
      themeColors.add(getComputedStyle(document.body).backgroundColor);
      const images = [...document.querySelectorAll('.titlelogo, .about img')];
      await Promise.all(images.map(image => image.complete && image.naturalWidth ? Promise.resolve() : new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('Logo load timed out')), 5000);
        image.addEventListener('load', () => { clearTimeout(timer); resolve(); }, { once: true });
        image.addEventListener('error', () => { clearTimeout(timer); reject(new Error('Logo load failed')); }, { once: true });
      })));
      check(images.every(image => image.src === window.syntaxLogos[theme] && image.dataset.logoTheme === theme), `logo follows ${theme}`);
      logoSources.add(images[0].src);
    }
    check(themeColors.size === 7, 'all theme palettes remain distinct');
    check(logoSources.size === 7, 'all logo palettes remain distinct');
    if (!logoSourceImage.complete) {
      await new Promise(resolve => {
        logoSourceImage.addEventListener('load', resolve, { once: true });
        logoSourceImage.addEventListener('error', resolve, { once: true });
      });
    }
    for (const color of [...new Set([...Object.values(window.syntaxLogoColors), '#12ab34'])]) {
      app.settings.theme = 'custom';
      app.settings.custom_color = color;
      updateEffects();
      const logo = document.querySelector('.titlelogo');
      check(logo.dataset.logoTheme === `custom:${color}`, `custom color ${color} uses an exact logo key`);
      check(customLogoCache.has(color) && logo.src.startsWith('data:image/png;base64,'), `custom color ${color} tints its own logo`);
    }
    for (let index = 0; index < 70; index++) tintedLogo('#' + (0x102030 + index).toString(16));
    check(customLogoCache.size === 64, 'custom logo cache remains bounded across many picker colors');
    const snow = window.snowfall;
    Object.assign(app.settings, { snow: true, motion: false });
    app.windowActive = false;
    updateEffects();
    check(snow.enabled && snow.canvas.width > 1, 'snow remains enabled while unfocused and other animations are disabled');
    app.windowActive = true;
    snow.setEnabled(true);
    cancelAnimationFrame(snow.frame);
    snow.settle(30, 2);
    check(snow.surface(5) > 12 && snow.particles.length <= 220, 'snow accumulates more without increasing the particle limit');
    const bank = snow.banks[5];
    snow.setEnabled(false);
    snow.setEnabled(true);
    cancelAnimationFrame(snow.frame);
    check(snow.banks[5] === bank, 'snow accumulation survives focus pauses');
    snow.setEnabled(false);
    app.settings.theme = 'purple';
    updateEffects();
    for (let index = 0; index < 20; index++) toast('Regression fixture');
    check(document.querySelectorAll('.toast').length === 5, 'toast queue is bounded');
    document.getElementById('toasts').replaceChildren();
    switchPage('flags');
    return { passed: assertions.length, assertions, flags: rows.length,
      idlePollMs: Math.round(idlePollMs * 100) / 100,
      domElements: document.querySelectorAll('*').length,
      renderedCatalogRows: document.querySelectorAll('.catalog-row').length };
  } finally {
    clearTimeout(pollTimer);
    if (app.modal) closeModal();
    stopExternalView();
    clearTimeout(externalSaveTimer);
    clearTimeout(colorTimer);
    clearTimeout(opacityTimer);
    colorTimer = opacityTimer = null;
    pendingOpacity = null;
    pendingColor = '';
    await preferenceQueue;
    window.pywebview = oldBridge;
    window.syntaxExternal.settings = oldExternal.settings || {};
    window.syntaxExternal.schema = oldExternal.schema || [];
    Object.assign(app, oldApp, { polling: null });
    Object.assign(externalModel, oldExternalModel);
    render();
    applyWallpaper();
    updateEffects();
    schedulePoll();
  }
})();
