#!/usr/bin/env node
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const project = path.resolve(__dirname, '..');
const args = process.argv.slice(2);
const filter = args.find(arg => arg.startsWith('--match='))?.slice(8) || '';
const screenshots = args.find(arg => arg.startsWith('--screenshots='))?.slice(14) || '';
const assets = {
  ok: true,
  runtime: fs.readFileSync(path.join(project, 'lua-vm/luau-web.js'), 'utf8'),
  worker: fs.readFileSync(path.join(project, 'lua-vm/worker.js'), 'utf8'),
  bootstrap: fs.readFileSync(path.join(project, 'lua-vm/bootstrap.luau'), 'utf8'),
};

function findPlaywright() {
  const candidates = [process.env.PLAYWRIGHT_MODULE, 'playwright', 'playwright-core'];
  const nodeModules = path.resolve(path.dirname(process.execPath), '../lib/node_modules');
  for (const root of [nodeModules, '/usr/local/lib/node_modules', '/usr/lib/node_modules']) {
    for (const name of ['playwright', 'playwright-core']) candidates.push(path.join(root, name));
  }
  for (const name of candidates.filter(Boolean)) {
    try { return require(name); } catch (error) {
      if (error.code !== 'MODULE_NOT_FOUND') throw error;
    }
  }
  throw new Error('Playwright is required; set PLAYWRIGHT_MODULE.');
}

function findFirefox(firefox) {
  if (process.env.FIREFOX_EXECUTABLE) return process.env.FIREFOX_EXECUTABLE;
  if (fs.existsSync(firefox.executablePath())) return firefox.executablePath();
  const cache = process.env.PLAYWRIGHT_BROWSERS_PATH || path.join(os.homedir(), '.cache/ms-playwright');
  if (fs.existsSync(cache)) {
    for (const entry of fs.readdirSync(cache).filter(name => /^firefox-\d+$/.test(name)).sort().reverse()) {
      const executable = path.join(cache, entry, 'firefox/firefox');
      if (fs.existsSync(executable)) return executable;
    }
  }
  throw new Error('No existing Firefox binary found; set FIREFOX_EXECUTABLE.');
}

async function prepare(page) {
  await page.exposeFunction('packagedLuaAssets', async () => assets);
  await page.goto(pathToFileURL(path.join(project, 'ui.html')).href);
  await page.waitForFunction(() => app.ready);
  await page.evaluate(async () => {
    clearTimeout(pollTimer);
    if (app.polling) await app.polling;
    clearTimeout(pollTimer);
    clearTimeout(startupTimer);
    stopExternalView();
    app.settings.snow = false;
    window.snowfall.setEnabled(false);
    const initialState = window.pywebview.api.get_state();
    const settings = { ...app.settings, synenter: true, external_enabled: true };
    const external = { enabled: true, running: true, supported: true, acknowledged: true };
    const calls = { runtime: 0, rpc: [], files: [], views: [], preferences: [] };
    const rows = [{ id: 'browser-flag', name: 'DFIntBrowser', prefix: 'DFInt', suffix: 'Browser', type: 'int', value: '10', enabled: true }];
    const presets = [false, true].map(builtin => ({ id: builtin ? 'browser-builtin' : 'browser-saved', name: builtin ? 'Browser built-in' : 'Browser saved', builtin,
      flags: { DFIntBrowser: '10' }, controls: { DFIntBrowser: { type: 'integer', label: 'Browser value' } }, rows }));
    const snapshot = { state: 'waiting', message: 'Waiting for Roblox', players: [], selected: 0,
      explorer: {}, writes: false };
    const api = {
      ...window.pywebview.api,
      get_state: async () => ({ ...initialState, rows, settings: { ...settings }, external: { ...external } }),
      get_presets: async () => ({ ok: true, items: presets, revision: initialState.preset_revision, catalog_revision: initialState.catalog_revision }),
      get_global_settings: async () => ({ ok: true, exists: true, path: 'browser-settings.xml', owners: ['UserGameSettings'], types: ['int'],
        items: [{ owner: 'UserGameSettings', name: 'QualityLevel', type: 'int', value: '10' }], error: '' }),
      get_lua_runtime: async () => { calls.runtime++; return window.packagedLuaAssets(); },
      lua_external_call: async call => {
        calls.rpc.push(call);
        if (call.op === 'root') return { ok: true, value: { kind: 'instance', ref: 1, name: 'Game', class: 'DataModel' } };
        if (call.op === 'get' && call.key === 'Name') return { ok: true, value: 'Fixture Game' };
        return { ok: true, value: null };
      },
      load_lua_script: async () => {
        calls.files.push({ action: 'open' });
        return { ok: true, source: 'print("opened")', name: 'opened.luau' };
      },
      save_lua_script: async (source, name) => {
        calls.files.push({ action: 'save', source, name });
        return { ok: true, name: 'saved.luau' };
      },
      get_external_view: async (revision, active) => {
        calls.views.push({ revision, active });
        return { ok: true, revision: 'browser-fixture', data: { snapshot } };
      },
      save_preferences: async (...values) => {
        calls.preferences.push(values);
        settings.external_enabled = !!values[8];
        external.enabled = external.running = settings.external_enabled;
        return { ok: true, preferences: { ...settings } };
      },
    };
    window.pywebview = { api };
    window.uiTest = { calls, settings, external, snapshot, rows, presets };
    app.rows = rows;
    app.settings = { ...settings };
    app.external = { ...external };
    Object.assign(externalModel, { tab: 'lua', loaded: true, snapshot, schema: [
      { tab: 'visuals', title: 'Visuals', controls: [] },
    ] });
    switchPage('external');
  });
}

async function writeSource(page, source) {
  await page.evaluate(source => {
    const editor = document.getElementById('lua-source');
    editor.value = source;
    editor.dispatchEvent(new Event('input', { bubbles: true }));
  }, source);
}

async function preview(page) {
  await page.evaluate(() => {
    for (const key of [BROWSER_PREFS_KEY, BROWSER_WALL_KEY, BROWSER_EXTERNAL_KEY]) localStorage.removeItem(key);
  });
  await page.reload();
  await page.waitForFunction(() => app.ready && logoSourceImage.complete && logoSourceImage.naturalWidth > 0);
  await page.evaluate(async () => {
    clearTimeout(pollTimer);
    if (app.polling) await app.polling;
    clearTimeout(pollTimer);
    clearTimeout(startupTimer);
    await savePreferences({ snow: false, motion: false });
    switchPage('settings');
    await loadWallpapers();
  });
}

async function click(page, selector) {
  await page.evaluate(selector => {
    const button = document.querySelector(selector);
    if (!button) throw new Error('Missing DOM button: ' + selector);
    button.click();
  }, selector);
}

async function imagePixels(page, image) {
  await image.scrollIntoViewIfNeeded();
  await image.evaluate(image => image.decode());
  const bounds = await image.boundingBox();
  return page.screenshot({ animations: 'disabled', clip: {
    x: Math.round(bounds.x + bounds.width / 2) - 16, y: Math.round(bounds.y + bounds.height / 2) - 8,
    width: 32, height: 16,
  } });
}

async function terminal(page) {
  await page.waitForFunction(() => !luaModel.busy && !['queued', 'running'].includes(luaModel.current.state), null, { timeout: 16000 });
}

async function state(page) {
  return page.evaluate(() => ({
    state: luaModel.current.state, error: luaModel.error, currentError: luaModel.current.error || '',
    output: luaModel.current.output, source: luaModel.source, name: luaModel.name, busy: luaModel.busy,
    worker: !!luaModel.worker, workerUrl: luaModel.workerUrl, timer: luaModel.timer,
    requests: luaModel.requests.size,
    status: document.getElementById('lua-status')?.textContent,
    visibleSource: document.getElementById('lua-source')?.value,
    visibleName: document.getElementById('lua-name')?.textContent,
    executeDisabled: document.querySelector('[data-lua-action="execute"]')?.disabled,
    stopDisabled: document.querySelector('[data-lua-action="stop"]')?.disabled,
    calls: uiTest.calls,
    external: app.external,
  }));
}

function cleaned(result) {
  assert.equal(result.worker, false, JSON.stringify(result));
  assert.equal(result.workerUrl, '', JSON.stringify(result));
  assert.equal(result.timer, null, JSON.stringify(result));
  assert.equal(result.requests, 0, JSON.stringify(result));
}

const tests = [];
const test = (name, body) => tests.push({ name, body });

test('snowfall follows the display refresh without delaying frames or starting duplicate loops', async page => {
  const result = await page.evaluate(async () => {
    const request = window.requestAnimationFrame.bind(window);
    const snow = window.snowfall;
    let frames = 0, paints = 0, callbacks = 0, monitor = 0;
    window.requestAnimationFrame = callback => request(time => {
      if (callback === snow.tick) callbacks++;
      const previous = snow.lastTime;
      callback(time);
      if (snow.enabled && snow.lastTime !== previous) paints++;
    });
    const refresh = () => { frames++; monitor = request(refresh); };
    try {
      app.settings.snow = true;
      updateEffects();
      for (let index = 0; index < 10; index++) snow.start();
      monitor = request(refresh);
      const started = performance.now();
      await new Promise(resolve => setTimeout(resolve, 1200));
      return { frames, paints, callbacks, elapsed: performance.now() - started };
    } finally {
      snow.setEnabled(false);
      app.settings.snow = false;
      cancelAnimationFrame(monitor);
      window.requestAnimationFrame = request;
    }
  });
  assert.ok(result.frames >= 10, JSON.stringify(result));
  assert.ok(result.paints >= result.frames * .9, JSON.stringify(result));
  assert.ok(result.paints <= result.frames + 1, JSON.stringify(result));
  assert.ok(result.callbacks <= result.frames + 1, JSON.stringify(result));
});

test('snow accumulates above the status bar and follows its height and window resizes', async page => {
  await page.evaluate(() => { app.settings.snow = true; switchPage('flags'); updateEffects(); });
  for (const [width, height, footerHeight] of [[1240, 800, 28], [950, 700, 46], [390, 600, 28]]) {
    await page.setViewportSize({ width, height });
    await page.locator('.connection').evaluate((footer, height) => { footer.style.minHeight = height + 'px'; }, footerHeight);
    await page.waitForFunction(() => Math.abs(snowfall.canvas.getBoundingClientRect().bottom - document.querySelector('.connection').getBoundingClientRect().top) < 1);
    const result = await page.evaluate(() => {
      const snow = window.snowfall;
      const footer = document.querySelector('.connection').getBoundingClientRect();
      for (let index = 0; index < 30; index++) snow.settle(window.innerWidth / 2, 2);
      const bank = Math.floor(window.innerWidth / 2 / 6);
      const bounds = snow.canvas.getBoundingClientRect();
      const x = Math.round(window.innerWidth / 2);
      return { surface: bounds.top + snow.height - snow.surface(bank), bottom: bounds.bottom, footer: footer.top,
        canvasHeight: snow.canvas.height, expectedHeight: Math.round(snow.height * snow.ratio),
        bank: snow.banks[bank], finite: snow.particles.every(particle => [particle.x, particle.y].every(Number.isFinite)),
        status: document.getElementById('side-status').textContent,
        overlay: !!document.elementFromPoint(x, footer.top + footer.height / 2)?.closest('.connection') };
    });
    assert.ok(result.bank > 20, JSON.stringify(result));
    assert.ok(result.surface < result.footer - 20, JSON.stringify(result));
    assert.ok(Math.abs(result.bottom - result.footer) < 1, JSON.stringify(result));
    assert.equal(result.canvasHeight, result.expectedHeight);
    assert.equal(result.finite, true);
    assert.equal(result.status, 'Waiting for Roblox');
    assert.equal(result.overlay, true);
  }
});

test('hidden snowfall pauses and resumes with one loop while preserving accumulated snow', async page => {
  const result = await page.evaluate(async () => {
    const hidden = Object.getOwnPropertyDescriptor(document, 'hidden');
    const snow = window.snowfall;
    let paused = false;
    try {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => paused });
      app.settings.snow = true;
      updateEffects();
      snow.settle(30, 2);
      paused = true;
      document.dispatchEvent(new Event('visibilitychange'));
      const before = snow.particles.map(particle => [particle.x, particle.y]);
      const bank = snow.banks[5];
      await new Promise(resolve => setTimeout(resolve, 80));
      const stopped = snow.frame === 0 && JSON.stringify(before) === JSON.stringify(snow.particles.map(particle => [particle.x, particle.y]));
      paused = false;
      document.dispatchEvent(new Event('visibilitychange'));
      await new Promise(resolve => setTimeout(resolve, 80));
      const resumed = JSON.stringify(before) !== JSON.stringify(snow.particles.map(particle => [particle.x, particle.y]));
      snow.setEnabled(false);
      const released = snow.frame === 0 && snow.canvas.width === 1 && snow.canvas.height === 1 && snow.particles.length === 0;
      snow.setEnabled(true);
      return { stopped, resumed, released, bankRetained: snow.banks[5] > bank * .99 };
    } finally {
      snow.setEnabled(false);
      app.settings.snow = false;
      if (hidden) Object.defineProperty(document, 'hidden', hidden);
      else delete document.hidden;
    }
  });
  assert.deepEqual(result, { stopped: true, resumed: true, released: true, bankRetained: true });
});

test('inactive window releases the snow canvas and restores accumulated snow', async page => {
  const result = await page.evaluate(() => {
    app.settings.snow = true;
    app.settings.potato = false;
    updateEffects();
    const snow = window.snowfall;
    snow.banks.fill(9);
    const active = { enabled: snow.enabled, width: snow.canvas.width };
    window.syntaxWindowActive(false);
    const hidden = { enabled: snow.enabled, width: snow.canvas.width, frame: snow.frame };
    app.windowActive = true;
    updateEffects();
    const restored = { enabled: snow.enabled, width: snow.canvas.width, banks: [...snow.banks].every(value => value > 8) };
    snow.setEnabled(false);
    return { active, hidden, restored };
  });
  assert.equal(result.active.enabled, true);
  assert.deepEqual(result.hidden, { enabled: false, width: 1, frame: 0 });
  assert.deepEqual(result.restored, { enabled: true, width: result.active.width, banks: true });
});

test('top navigation reveals the hovered label and pushes following icons', async page => {
  await page.evaluate(() => { app.settings.motion = true; switchPage('flags'); });
  await page.mouse.move(600, 200);
  const initial = await page.evaluate(() => {
    const tabs = [...document.querySelectorAll('.top-navigation .navbtn')];
    return tabs.map(tab => ({ x: tab.getBoundingClientRect().x, width: tab.getBoundingClientRect().width,
      opacity: getComputedStyle(tab.querySelector('.nav-label')).opacity,
      label: tab.getAttribute('aria-label'), icons: tab.querySelectorAll('svg').length }));
  });
  assert.ok(initial.every(tab => tab.opacity === '0' && Math.abs(tab.width - 36) < 1));
  assert.ok(initial.every(tab => tab.label && tab.icons === 1));
  assert.ok(Math.abs((initial[0].x + initial.at(-1).x + initial.at(-1).width) / 2 - 620) < 1, 'default icons are centered in the window');
  await page.locator('.top-navigation [data-page="browse"]').hover();
  await page.waitForFunction(() => getComputedStyle(document.querySelector('[data-page="browse"] .nav-label')).opacity === '1');
  await page.evaluate(() => Promise.all(document.querySelector('[data-page="browse"] .nav-label').getAnimations().map(animation => animation.finished)));
  const expanded = await page.evaluate(() => [...document.querySelectorAll('.top-navigation .navbtn')].map(tab => ({
    x: tab.getBoundingClientRect().x, width: tab.getBoundingClientRect().width,
    opacity: getComputedStyle(tab.querySelector('.nav-label')).opacity,
  })));
  const growth = expanded[1].width - initial[1].width;
  assert.ok(growth > 30);
  assert.equal(expanded[0].x, initial[0].x);
  assert.equal(expanded[1].x, initial[1].x);
  assert.ok(expanded.slice(2).every((tab, index) => Math.abs(tab.x - initial[index + 2].x - growth) < 1));
  assert.ok(expanded.filter((tab, index) => index !== 1).every(tab => tab.opacity === '0'));
  await page.mouse.move(600, 200);
  await page.waitForFunction(() => getComputedStyle(document.querySelector('[data-page="browse"] .nav-label')).opacity === '0');
  await page.evaluate(() => Promise.all(document.querySelector('[data-page="browse"] .nav-label').getAnimations().map(animation => animation.finished)));
  const collapsed = await page.locator('.top-navigation .navbtn').evaluateAll(tabs => tabs.map(tab => ({
    x: tab.getBoundingClientRect().x, width: tab.getBoundingClientRect().width,
  })));
  assert.ok(collapsed.every((tab, index) => Math.abs(tab.x - initial[index].x) < 1 && Math.abs(tab.width - initial[index].width) < 1));
  await page.locator('.top-navigation [data-page="flags"]').focus();
  await page.keyboard.press('Tab');
  assert.equal(await page.locator('.top-navigation [data-page="browse"]').evaluate(button => document.activeElement === button), true);
  assert.equal(await page.locator('[data-page="browse"] .nav-label').evaluate(label => getComputedStyle(label).opacity), '1');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  assert.equal(await page.locator('[data-page="browse"] .nav-label').evaluate(label => getComputedStyle(label).transitionProperty), 'opacity');
  assert.equal(await page.locator('.titlebrand .version').textContent(), 'v2.1');
  assert.equal(await page.locator('.header-links [data-action="discord"]').count(), 1);
  assert.equal(await page.locator('.header-links [data-page="credits"]').count(), 1);
});

test('Discord and Credits stay icon-only on hover without a Discord background', async page => {
  for (const selector of ['.header-links [data-action="discord"]', '.header-links [data-page="credits"]']) {
    const button = page.locator(selector);
    const read = () => button.evaluate(element => {
      const style = getComputedStyle(element);
      return { text: element.textContent.trim(), width: element.getBoundingClientRect().width,
        background: style.backgroundColor, shadow: style.boxShadow, border: style.borderTopWidth,
        label: element.getAttribute('aria-label'), title: element.getAttribute('title'), icons: element.querySelectorAll('svg').length };
    });
    await page.mouse.move(600, 200);
    const initial = await read();
    assert.equal(initial.text, '');
    assert.equal(initial.icons, 1);
    assert.ok(initial.label);
    assert.equal(initial.title, null);
    await button.hover();
    const hovered = await read();
    assert.equal(hovered.text, '');
    assert.equal(hovered.width, initial.width);
    assert.equal(hovered.background, 'rgba(0, 0, 0, 0)');
    assert.equal(hovered.shadow, 'none');
    if (selector.includes('discord')) assert.equal(hovered.border, '0px');
  }
});

test('top navigation remains centered when it fits and scrolls within narrow windows', async page => {
  await page.evaluate(() => { app.settings.motion = false; switchPage('flags'); updateEffects(); });
  for (const width of [1240, 950, 390, 320]) {
    await page.setViewportSize({ width, height: 800 });
    await page.mouse.move(10, 700);
    const result = await page.evaluate(() => {
      const navigation = document.querySelector('.top-navigation');
      navigation.scrollLeft = 0;
      const buttons = [...navigation.querySelectorAll('.navbtn:not([hidden])')];
      const first = buttons[0].getBoundingClientRect(), last = buttons.at(-1).getBoundingClientRect();
      return { center: (first.left + last.right) / 2, fits: navigation.scrollWidth <= navigation.clientWidth + 1,
        width: document.documentElement.scrollWidth, innerWidth: window.innerWidth,
        overflow: getComputedStyle(navigation).overflowX };
    });
    assert.ok(result.width <= result.innerWidth, `page overflow at ${width}px`);
    if (width >= 390) assert.ok(Math.abs(result.center - width / 2) < 1, `icons are not centered at ${width}px`);
    else {
      assert.equal(result.fits, false);
      assert.equal(result.overflow, 'auto');
      await page.locator('.top-navigation [data-page="settings"]').click();
      assert.equal(await page.evaluate(() => app.page), 'settings');
      await page.locator('.top-navigation [data-page="flags"]').click();
      assert.equal(await page.evaluate(() => app.page), 'flags');
    }
  }
});

test('wallpaper tint follows menu colors without recreating built-in images and restores original colors when off', async page => {
  await preview(page);
  const toggle = page.getByRole('switch', { name: 'Match menu color', exact: true });
  assert.equal(await toggle.getAttribute('data-preference'), 'wallpaper_tint');
  assert.equal(await toggle.getAttribute('aria-checked'), 'true');
  assert.equal(await toggle.evaluate(button => button.closest('.customize-card')?.querySelector('h2')?.textContent), 'Customize');
  const original = await page.evaluate(async () => {
    const images = [...document.querySelectorAll('#wallpaper-grid .wallpaper-item img')];
    await Promise.all(images.map(image => image.decode()));
    window.tintTest = { images, layer: document.getElementById('wallpaper'), mutations: [] };
    tintTest.observer = new MutationObserver(records => tintTest.mutations.push(...records));
    tintTest.observer.observe(document.getElementById('wallpaper-grid'), { childList: true, subtree: true });
    return { defaults: browserDefaults.wallpaper_tint, current: app.settings.wallpaper_tint,
      wallpaper: app.settings.wallpaper, background: tintTest.layer.style.backgroundImage,
      filter: getComputedStyle(tintTest.layer).filter, sources: images.map(image => image.src),
      filters: images.map(image => getComputedStyle(image).filter) };
  });
  assert.equal(original.defaults, true);
  assert.equal(original.current, true);
  assert.equal(original.wallpaper, 'builtin-grid');
  assert.equal(original.filter, 'none');
  assert.equal(original.sources.length, 5);
  assert.ok(original.filters.every(filter => filter === 'none'));
  const thumbnail = page.locator('[data-wallpaper="builtin-nebula"] img');
  const originalPixels = await imagePixels(page, thumbnail);
  await page.locator('#theme-select').selectOption('ocean');
  await page.evaluate(() => preferenceQueue);
  const oceanFilter = await page.locator('#wallpaper').evaluate(layer => getComputedStyle(layer).filter);
  assert.notEqual(oceanFilter, 'none');
  assert.ok(await page.locator('#wallpaper-grid img').evaluateAll((images, filter) => images.every(image => getComputedStyle(image).filter === filter), oceanFilter));
  assert.equal((await imagePixels(page, thumbnail)).equals(originalPixels), false, 'theme changes recolor the rendered thumbnail');
  const colors = new Set([oceanFilter]);
  for (const color of ['#12ab34', '#e43b45']) {
    await page.locator('#custom-color-hex').fill(color);
    await page.locator('#custom-color-hex').press('Tab');
    await page.evaluate(() => preferenceQueue);
    const filter = await page.locator('#wallpaper').evaluate(layer => getComputedStyle(layer).filter);
    assert.notEqual(filter, 'none');
    assert.equal(await page.evaluate(() => app.settings.custom_color), color);
    assert.ok(await page.locator('#wallpaper-grid img').evaluateAll((images, expected) => images.every(image => getComputedStyle(image).filter === expected), filter));
    colors.add(filter);
  }
  assert.equal(colors.size, 3);
  await toggle.click();
  await page.evaluate(() => preferenceQueue);
  assert.equal(await toggle.getAttribute('aria-checked'), 'false');
  assert.equal(await page.locator('#wallpaper').evaluate(layer => getComputedStyle(layer).filter), 'none');
  assert.equal((await imagePixels(page, thumbnail)).equals(originalPixels), true, 'switching tint off restores the original rendered colors');
  await page.locator('#theme-select').selectOption('forest');
  await page.evaluate(async () => {
    await preferenceQueue;
    for (let index = 0; index < 20; index++) { await poll(true); await loadWallpapers(); }
  });
  const unchanged = await page.evaluate(() => ({
    sameImages: tintTest.images.every((image, index) => image === document.querySelectorAll('#wallpaper-grid img')[index]),
    sameLayer: tintTest.layer === document.getElementById('wallpaper'), mutations: tintTest.mutations.length,
    background: tintTest.layer.style.backgroundImage, sources: tintTest.images.map(image => image.src),
    filters: tintTest.images.map(image => getComputedStyle(image).filter),
    persisted: JSON.parse(localStorage.getItem(BROWSER_PREFS_KEY)).wallpaper_tint,
  }));
  assert.equal(unchanged.sameImages, true);
  assert.equal(unchanged.sameLayer, true);
  assert.equal(unchanged.mutations, 0, 'color changes and unchanged polls preserve the wallpaper gallery DOM');
  assert.equal(unchanged.background, original.background);
  assert.deepEqual(unchanged.sources, original.sources);
  assert.ok(unchanged.filters.every(filter => filter === 'none'));
  assert.equal(unchanged.persisted, false);
  await page.reload();
  await page.waitForFunction(() => app.ready);
  await page.evaluate(async () => { switchPage('settings'); await loadWallpapers(); });
  assert.equal(await toggle.getAttribute('aria-checked'), 'false');
  assert.equal(await page.locator('#wallpaper').evaluate(layer => getComputedStyle(layer).filter), 'none');
  await toggle.click();
  await page.evaluate(() => preferenceQueue);
  assert.notEqual(await page.locator('#wallpaper').evaluate(layer => getComputedStyle(layer).filter), 'none');
  await page.reload();
  await page.waitForFunction(() => app.ready);
  await page.evaluate(async () => { switchPage('settings'); await loadWallpapers(); });
  assert.equal(await toggle.getAttribute('aria-checked'), 'true');
  assert.notEqual(await page.locator('#wallpaper').evaluate(layer => getComputedStyle(layer).filter), 'none');
});

test('wallpaper tint never recolors uploaded photos or their thumbnails', async page => {
  await preview(page);
  await page.evaluate(async () => {
    const canvas = document.createElement('canvas');
    canvas.width = 80;
    canvas.height = 45;
    const context = canvas.getContext('2d');
    context.fillStyle = '#ce803b';
    context.fillRect(0, 0, 40, 45);
    context.fillStyle = '#3868cb';
    context.fillRect(40, 0, 40, 45);
    const data = canvas.toDataURL('image/png');
    const file = new File([await (await fetch(data)).blob()], 'color-photo.png', { type: 'image/png' });
    await chooseWallpaper(file);
    window.uploadTest = { image: document.querySelector('.wallpaper-item[data-builtin="false"] img'),
      source: data, background: document.getElementById('wallpaper').style.backgroundImage };
  });
  const upload = page.locator('.wallpaper-item[data-builtin="false"] img');
  const originalPixels = await imagePixels(page, upload);
  for (const patch of [{ theme: 'ocean' }, { theme: 'custom', custom_color: '#ef4444' }, { wallpaper_tint: false }, { wallpaper_tint: true }]) {
    await page.evaluate(patch => savePreferences(patch), patch);
    const result = await page.evaluate(() => ({
      layer: getComputedStyle(document.getElementById('wallpaper')).filter,
      thumbnail: getComputedStyle(uploadTest.image).filter, builtin: document.getElementById('wallpaper').dataset.builtin,
      backgroundUnchanged: document.getElementById('wallpaper').style.backgroundImage === uploadTest.background,
      sourceUnchanged: uploadTest.image.src === uploadTest.source,
      sameImage: document.querySelector('.wallpaper-item[data-builtin="false"] img') === uploadTest.image,
      builtinFilters: [...document.querySelectorAll('.wallpaper-item[data-builtin="true"] img')].map(image => getComputedStyle(image).filter),
      tint: app.settings.wallpaper_tint,
    }));
    assert.equal(result.layer, 'none');
    assert.equal(result.thumbnail, 'none');
    assert.equal(result.builtin, 'false');
    assert.equal(result.backgroundUnchanged, true);
    assert.equal(result.sourceUnchanged, true);
    assert.equal(result.sameImage, true);
    assert.ok(result.builtinFilters.every(filter => result.tint ? filter !== 'none' : filter === 'none'));
    assert.equal((await imagePixels(page, upload)).equals(originalPixels), true, 'uploaded photo pixels remain unchanged');
  }
  await page.reload();
  await page.waitForFunction(() => app.ready);
  await page.evaluate(async () => { switchPage('settings'); await loadWallpapers(); });
  assert.equal(await page.locator('.wallpaper-item.selected').getAttribute('data-builtin'), 'false');
  assert.equal(await page.locator('#wallpaper').evaluate(layer => getComputedStyle(layer).filter), 'none');
  assert.equal(await upload.evaluate(image => getComputedStyle(image).filter), 'none');
});

test('browser preview creates theme logos only when requested and reuses cached colors', async page => {
  await preview(page);
  assert.deepEqual(await page.evaluate(() => Object.keys(window.syntaxLogos)), ['purple']);
  await page.evaluate(() => savePreferences({ theme: 'ocean' }));
  await page.waitForFunction(() => document.querySelector('.titlelogo').complete && document.querySelector('.titlelogo').naturalWidth > 0);
  const first = await page.evaluate(() => ({ source: document.querySelector('.titlelogo').src,
    key: document.querySelector('.titlelogo').dataset.logoTheme, generated: Object.keys(window.syntaxLogos), size: customLogoCache.size }));
  assert.equal(first.key, 'ocean');
  assert.deepEqual(first.generated.sort(), ['ocean', 'purple']);
  await page.evaluate(async () => {
    await savePreferences({ theme: 'purple' });
    await savePreferences({ theme: 'ocean' });
    for (let index = 0; index < 20; index++) updateEffects();
  });
  assert.deepEqual(await page.evaluate(() => ({ source: document.querySelector('.titlelogo').src,
    key: document.querySelector('.titlelogo').dataset.logoTheme, generated: Object.keys(window.syntaxLogos), size: customLogoCache.size })),
  { ...first, generated: ['purple', 'ocean'] });
});

test('Lua VM placement, unlocked External tab and program-only navigation', async page => {
  const result = await page.evaluate(() => {
    const tabs = [...document.querySelectorAll('[data-external-tab]')].map(node => node.textContent);
    const nav = [...document.querySelectorAll('.navbtn[data-page]')].map(node => node.dataset.page);
    const canvas = !!document.querySelector('#external-body canvas, #external-body img');
    switchPage('settings');
    const ingame = !!document.querySelector('[data-preference="in_game_ui"]');
    return { tabs, nav, canvas, ingame, defaultEnabled: Object.hasOwn(browserDefaults, 'in_game_ui') };
  });
  assert.deepEqual(result.tabs, ['Visuals', 'Combat', 'World', 'Players', 'Lua VM', 'Explorer']);
  assert.equal(result.nav[result.nav.indexOf('flags') + 1], 'browse');
  assert.equal(result.nav[result.nav.indexOf('flags') + 2], 'external');
  for (const page of ['flags', 'presets', 'scc', 'community', 'global-settings', 'logs', 'settings', 'credits']) {
    assert(result.nav.includes(page), page);
  }
  assert.equal(result.canvas, false);
  assert.equal(result.ingame, false);
  assert.equal(result.defaultEnabled, false);
});

test('Browse FFlags shows offsets and exact defaults on its own page', async page => {
  await page.evaluate(() => {
    uiTest.calls.catalog = [];
    const state = window.pywebview.api.get_state;
    let added = null;
    window.pywebview.api.get_state = async (...args) => {
      const result = await state(...args);
      return added ? { ...result, rows: [...result.rows, added], revision: result.revision + 1 } : result;
    };
    window.pywebview.api.add_catalog_flag = async name => {
      added = { id: 'added-first', name: 'FFlagFirst', prefix: 'FFlag', suffix: name, type: 'bool', value: 'false', enabled: true };
      return { ok: true };
    };
    window.pywebview.api.get_catalog = async (...args) => {
      uiTest.calls.catalog.push(args);
      return { ok: true, revision: app.catalogRevision, count: 3, total: 3, page: 0, more: false, items: [
        { name: 'First', full_name: 'FFlagFirst', clean: 'First', type: 'bool', rva: '0x2000', value: 'false' },
        { name: 'Second', full_name: 'DFIntSecond', clean: 'Second', type: 'int', rva: '0x3000', value: '0' },
        { name: 'Missing', full_name: 'Missing', clean: 'Missing', type: 'unknown', rva: '0x4000', value: '***' },
      ] };
    };
    switchPage('flags');
  });
  assert.equal(await page.locator('#catalog-scroll').count(), 0);
  await click(page, '[data-page="browse"]');
  await page.waitForSelector('.catalog-row');
  assert.deepEqual(await page.locator('.catalog-table th').allTextContents(), ['FFlag', 'Offset', 'Default value', '']);
  assert.deepEqual(await page.locator('.catalog-row').first().locator('td').allTextContents(), ['FFlagFirst', '0x2000', 'false', '']);
  assert.equal(await page.locator('.catalog-row').nth(1).locator('.catalog-value').textContent(), '0');
  assert.equal(await page.locator('.catalog-row').nth(2).locator('.catalog-value').textContent(), '***');
  await click(page, '[data-catalog-add="First"]');
  await page.waitForFunction(() => app.rows.some(row => row.name === 'FFlagFirst'));
  assert.equal(await page.locator('[data-catalog-add="First"]').isDisabled(), true);
  assert.equal(await page.evaluate(() => app.page), 'browse');
  await page.locator('#catalog-search').fill('Second');
  await page.waitForFunction(() => uiTest.calls.catalog.at(-1)?.[0] === 'Second');
  await page.setViewportSize({ width: 950, height: 700 });
  assert.equal(await page.locator('.catalog-table').isVisible(), true);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
});

test('automatic local offset recovery appears only in Settings and never exposes a dump notification', async page => {
  await page.evaluate(() => {
    app.settings.offset_source = 'theo';
    app.offsets = { state: 'ready', message: 'Offsets ready', version: 'version-1234567890abcdef', source: 'local', count: 4 };
    app.dump = { state: 'idle', message: '', count: 0, path: '' };
    switchPage('settings');
  });
  assert.equal(await page.locator('#offset-source').inputValue(), 'theo');
  assert.equal(await page.locator('#offset-source-detail').textContent(), 'Local dump · Offsets ready · version-1234567890abcdef');
  assert.equal(await page.locator('#local-offset-actions').isVisible(), false);
  assert.equal(await page.locator('#dump-status').isVisible(), false);
  await click(page, '[data-page="browse"]');
  assert.equal(await page.locator('#catalog-source-label').textContent(), 'Offsets');
});

test('Un-Inject is left of Apply and reports queued restoration without deleting flags', async page => {
  await page.evaluate(() => {
    uiTest.calls.uninject = 0;
    uiTest.status = { state: 'active', flags: {}, revision: 1 };
    const state = window.pywebview.api.get_state;
    window.pywebview.api.get_state = async (...args) => ({ ...await state(...args), status: uiTest.status });
    window.pywebview.api.uninject_flags = async () => {
      uiTest.calls.uninject++;
      uiTest.status = { state: 'restoring', flags: {}, revision: 2 };
      return { ok: true, queued: true };
    };
    switchPage('flags');
  });
  assert.equal(await page.locator('[data-action="apply"]').evaluate(element => element.previousElementSibling.dataset.action), 'uninject');
  await click(page, '[data-action="uninject"]');
  await page.waitForFunction(() => app.status.state === 'restoring' && !app.uninjecting);
  assert.equal(await page.locator('[data-action="apply"]').isDisabled(), true);
  assert.equal(await page.locator('[data-action="uninject"]').isDisabled(), true);
  await page.evaluate(async () => {
    uiTest.status = { state: 'un-injected', flags: {}, revision: 3 };
    await poll(true);
  });
  assert.equal(await page.locator('[data-action="apply"]').isEnabled(), true);
  assert.equal(await page.locator('#side-status').textContent(), 'FFlags un-injected');
  assert.equal(await page.locator('[data-row]').count(), 1);
  assert.equal(await page.evaluate(() => uiTest.calls.uninject), 1);
});

test('real SHA-256 browser validation accepts the requested released sequence', async page => {
  await page.evaluate(() => {
    delete app.settings.synenter;
    delete uiTest.settings.synenter;
    localStorage.removeItem(BROWSER_PREFS_KEY);
    window.pywebview.api.unlock_external = browserApi().unlock_external;
    switchPage('settings');
  });
  for (const key of ['Control', 's', 'y', 'n', 't', 'a', 'x', 'h', 'a', 'x', 'Enter']) await page.keyboard.press(key);
  await page.evaluate(() => preferenceQueue);
  assert.equal(await page.locator('[data-page="external"]').isVisible(), true);
  assert.equal(await page.evaluate(() => browserPrefs().synenter), true);
});

test('hidden External tab requires released sequential keys and survives saved preferences and restart', async page => {
  const keys = ['Control', '1', '2', '3', '4', '5', '6', '7', '8', '9', 'Enter'];
  await page.evaluate(() => {
    delete app.settings.synenter;
    delete uiTest.settings.synenter;
    app.external.enabled = app.external.running = uiTest.external.enabled = uiTest.external.running = false;
    app.settings.external_enabled = uiTest.settings.external_enabled = false;
    uiTest.calls.unlock = [];
    window.pywebview.api.unlock_external = async sequence => {
      uiTest.calls.unlock.push(sequence);
      if (sequence !== 'control|1|2|3|4|5|6|7|8|9|enter') return { ok: false, error: 'Invalid sequence' };
      if (!browserSavePrefs({ ...browserPrefs(), synenter: true })) return { ok: false, error: BROWSER_STORAGE_ERROR };
      uiTest.settings.synenter = true;
      return { ok: true, synenter: true };
    };
    switchPage('settings');
  });
  assert.equal(await page.locator('[data-page="external"]').isVisible(), false);
  assert.equal(await page.locator('[data-action="external-toggle"],[data-action="external-enable"]').count(), 0);
  await page.keyboard.down('Control');
  for (const key of keys.slice(1)) await page.keyboard.press(key);
  await page.keyboard.up('Control');
  assert.equal(await page.evaluate(() => uiTest.calls.unlock.length), 0);
  for (const key of ['Control', '2', '1', ...keys.slice(3)]) await page.keyboard.press(key);
  await page.evaluate(() => preferenceQueue);
  assert.equal(await page.locator('[data-page="external"]').isVisible(), false);
  await page.keyboard.press('Control');
  await page.keyboard.down('1');
  await page.keyboard.down('1');
  await page.keyboard.up('1');
  for (const key of keys.slice(2)) await page.keyboard.press(key);
  assert.equal(await page.evaluate(() => uiTest.calls.unlock.length), 1);
  await page.keyboard.press('Control');
  await page.keyboard.press('1');
  await page.evaluate(() => window.dispatchEvent(new Event('blur')));
  for (const key of keys.slice(2)) await page.keyboard.press(key);
  assert.equal(await page.evaluate(() => uiTest.calls.unlock.length), 1);
  await page.evaluate(() => {
    uiTest.calls.accidentalClicks = 0;
    const button = document.querySelector('[data-action="dump-offsets"]');
    button.addEventListener('click', () => { uiTest.calls.accidentalClicks++; });
    button.focus();
  });
  for (const key of keys) await page.keyboard.press(key);
  await page.waitForSelector('[data-page="external"]:not([hidden])');
  assert.equal(await page.evaluate(() => uiTest.calls.accidentalClicks), 0);
  assert.equal(await page.evaluate(() => app.page), 'settings');
  assert.equal(await page.evaluate(() => app.external.enabled), false);
  assert.equal(await page.locator('[data-action="external-toggle"],[data-action="external-enable"]').count(), 0);
  await page.evaluate(async () => {
    await preferenceQueue;
    await savePreferences({ motion: false });
  });
  assert.equal(await page.evaluate(() => app.settings.synenter), true);
  assert.equal(await page.evaluate(() => browserPrefs().synenter), true);
  await click(page, '[data-page="external"]');
  await page.evaluate(() => preferenceQueue);
  assert.equal(await page.evaluate(() => app.external.enabled), true);
  assert.equal(await page.locator('[data-action="external-disable"]').count(), 0);
  await page.evaluate(() => savePreferences({ external_enabled: false }));
  await page.waitForFunction(() => app.page === 'flags');
  assert.equal(await page.evaluate(() => app.external.enabled), false);
  assert.equal(await page.locator('[data-page="external"]').isVisible(), true);
  await click(page, '[data-page="external"]');
  await page.evaluate(() => preferenceQueue);
  assert.equal(await page.evaluate(() => app.external.enabled), true);
  await page.reload();
  await page.waitForFunction(() => app.ready);
  await page.evaluate(() => switchPage('settings'));
  assert.equal(await page.locator('[data-page="external"]').isVisible(), true);
  assert.equal(await page.locator('[data-action="external-toggle"],[data-action="external-enable"]').count(), 0);
});

test('physical unlock sequence works with Turkish, German, French and non-Latin key labels', async page => {
  const result = await page.evaluate(async () => {
    const codes = ['ControlLeft', 'KeyS', 'KeyY', 'KeyN', 'KeyT', 'KeyA', 'KeyX', 'KeyH', 'KeyA', 'KeyX', 'Enter'];
    const layouts = [
      ['Control', 's', 'y', 'n', 't', 'a', 'x', 'h', 'a', 'x', 'Enter'],
      ['Control', 's', 'z', 'n', 't', 'a', 'x', 'h', 'a', 'x', 'Enter'],
      ['Control', 's', 'y', 'n', 't', 'q', 'x', 'h', 'q', 'x', 'Enter'],
      ['Control', 'S', 'Y', 'N', 'T', 'A', 'X', 'H', 'A', 'X', 'Enter'],
      ['Control', 'ы', 'н', 'т', 'е', 'ф', 'ч', 'р', 'ф', 'ч', 'Enter'],
    ];
    const sequences = [];
    window.pywebview.api.unlock_external = async sequence => {
      sequences.push(sequence);
      if (sequence !== 'control|s|y|n|t|a|x|h|a|x|enter') return { ok: false, error: 'Invalid sequence' };
      uiTest.settings.synenter = true;
      return { ok: true, synenter: true };
    };
    for (const keys of layouts) {
      delete app.settings.synenter;
      delete uiTest.settings.synenter;
      resetSynenter();
      syncPreferences();
      for (let index = 0; index < codes.length; index++) {
        const event = { key: keys[index], code: codes[index], bubbles: true, cancelable: true };
        document.dispatchEvent(new KeyboardEvent('keydown', event));
        document.dispatchEvent(new KeyboardEvent('keyup', event));
      }
      await preferenceQueue;
      if (app.settings.synenter !== true) throw new Error('Keyboard layout failed');
    }
    return sequences;
  });
  assert.equal(result.length, 5);
  assert.ok(result.every(sequence => sequence === 'control|s|y|n|t|a|x|h|a|x|enter'));
});

test('logical unlock letters also work on Dvorak positions', async page => {
  const result = await page.evaluate(async () => {
    const keys = ['Control', 's', 'y', 'n', 't', 'a', 'x', 'h', 'a', 'x', 'Enter'];
    const codes = ['ControlRight', 'Semicolon', 'KeyT', 'KeyL', 'KeyK', 'KeyA', 'KeyB', 'KeyJ', 'KeyA', 'KeyB', 'Enter'];
    delete app.settings.synenter;
    delete uiTest.settings.synenter;
    resetSynenter();
    syncPreferences();
    const attempts = [];
    window.pywebview.api.unlock_external = async sequence => {
      attempts.push(sequence);
      if (sequence !== 'control|s|y|n|t|a|x|h|a|x|enter') return { ok: false, error: 'Invalid sequence' };
      uiTest.settings.synenter = true;
      return { ok: true, synenter: true };
    };
    for (let index = 0; index < codes.length; index++) {
      const event = { key: keys[index], code: codes[index], bubbles: true, cancelable: true };
      document.dispatchEvent(new KeyboardEvent('keydown', event));
      document.dispatchEvent(new KeyboardEvent('keyup', event));
    }
    await preferenceQueue;
    return { attempts, unlocked: app.settings.synenter };
  });
  assert.equal(result.unlocked, true);
  assert.equal(result.attempts.at(-1), 'control|s|y|n|t|a|x|h|a|x|enter');
});

test('standalone HTML exposes External controls and retains local switch values', async page => {
  await page.evaluate(() => { localStorage.removeItem(BROWSER_PREFS_KEY); localStorage.removeItem(BROWSER_EXTERNAL_KEY); });
  await page.reload();
  await page.waitForFunction(() => app.ready);
  assert.equal(await page.locator('[data-page="external"]').isVisible(), true);
  assert.equal(await page.evaluate(() => Object.hasOwn(browserPrefs(), 'synenter')), false);
  assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem(BROWSER_PREFS_KEY) || '{}').synenter), undefined);
  await click(page, '[data-page="external"]');
  await page.waitForSelector('[data-external-field="esp.enabled"]');
  assert.equal(await page.locator('[data-external-tab]').count(), 6);
  assert.equal(await page.locator('#modal-back').isVisible(), false);
  assert.equal(await page.locator('#content').textContent().then(text => text.includes('available on Windows')), false);
  await click(page, '[data-external-field="esp.enabled"]');
  await page.evaluate(async () => { await flushExternalSettings(); await savePreferences({ stream_proof: true }); });
  await page.reload();
  await page.waitForFunction(() => app.ready);
  await click(page, '[data-page="external"]');
  await page.waitForSelector('[data-external-field="esp.enabled"]');
  assert.equal(await page.locator('[data-external-field="esp.enabled"]').getAttribute('aria-checked'), 'false');
  assert.equal(await page.evaluate(() => app.settings.stream_proof), true);
  for (const tab of ['combat', 'world', 'players', 'lua', 'explorer']) {
    await click(page, `[data-external-tab="${tab}"]`);
    assert.ok(await page.locator('#external-body').isVisible());
  }
  await page.evaluate(async () => { await savePreferences({ external_enabled: false }); });
  assert.equal(await page.evaluate(() => app.external.enabled), false);
});

test('native bridge still gates External without a saved unlock', async page => {
  await page.evaluate(async () => {
    stopExternalView();
    window.syntaxNative = true;
    delete uiTest.settings.synenter;
    delete app.settings.synenter;
    app.page = 'flags';
    render();
    await poll(true);
  });
  assert.equal(await page.locator('[data-page="external"]').isVisible(), false);
  await page.evaluate(() => switchPage('external'));
  assert.equal(await page.evaluate(() => app.page), 'flags');
  await page.evaluate(() => { app.page = 'external'; render(); });
  assert.equal(await page.evaluate(() => app.page), 'flags');
  assert.equal(await page.locator('[data-external-tab],#external-body,#external-idle').count(), 0);
});

test('native unlock notifications preserve the active FFlags editor across stale polls and saves', async page => {
  await page.evaluate(() => {
    delete app.settings.synenter;
    delete uiTest.settings.synenter;
    app.external.enabled = app.external.running = uiTest.external.enabled = uiTest.external.running = false;
    app.settings.external_enabled = uiTest.settings.external_enabled = false;
    switchPage('flags');
    uiTest.editor = document.querySelector('input[data-value]');
    uiTest.editor.focus();
    uiTest.editor.value = 'unfinished notification edit';
    uiTest.editor.dispatchEvent(new Event('input', { bubbles: true }));
    const original = window.pywebview.api.get_state;
    window.pywebview.api.get_state = async (...args) => {
      const stale = await original(...args);
      return new Promise(resolve => { uiTest.releaseState = () => resolve(stale); });
    };
    uiTest.stalePoll = poll(true);
  });
  await page.waitForFunction(() => !!uiTest.releaseState);
  const result = await page.evaluate(async () => {
    window.syntaxExternalUnlocked();
    window.syntaxExternalUnlocked();
    uiTest.releaseState();
    await uiTest.stalePoll;
    window.pywebview.api.get_state = async () => ({ ok: false });
    await savePreferences({ motion: false });
    return { page: app.page, unlocked: app.settings.synenter, enabled: app.external.enabled, modal: !!app.modal,
      sameEditor: document.querySelector('input[data-value]') === uiTest.editor, focused: document.activeElement === uiTest.editor,
      value: uiTest.editor.value, writes: uiTest.calls.preferences.map(values => values[8]) };
  });
  assert.deepEqual(result, { page: 'flags', unlocked: true, enabled: false, modal: false, sameEditor: true, focused: true, value: 'unfinished notification edit', writes: [false] });
  assert.equal(await page.locator('[data-page="external"]').isVisible(), true);
});

test('remote unlock polling and notifications update both shared windows without replacing preset or Settings drafts', async page => {
  const second = await page.context().newPage();
  const errors = [];
  second.on('pageerror', error => errors.push(String(error)));
  try {
    await prepare(second);
    for (const [view, target] of [[page, 'presets'], [second, 'settings']]) {
      await view.bringToFront();
      await view.evaluate(async target => {
        delete app.settings.synenter;
        delete uiTest.settings.synenter;
        app.external.enabled = app.external.running = uiTest.external.enabled = uiTest.external.running = false;
        app.settings.external_enabled = uiTest.settings.external_enabled = false;
        switchPage(target);
        if (target === 'presets') {
          await refreshPresets();
          newPresetModal();
          document.getElementById('preset-name').value = 'Unfinished preset';
          app.draft.mode = 'json';
          app.draft.json = '{"DFIntBrowser":"42"}';
          renderDraftEditor();
          uiTest.editor = document.getElementById('preset-json');
        } else {
          uiTest.editor = document.getElementById('custom-color-hex');
          uiTest.editor.value = '#12ab3';
        }
      }, target);
      if (target === 'presets') await view.waitForFunction(() => document.activeElement?.id === 'preset-name');
      await view.evaluate(async () => {
        uiTest.editor.focus();
        uiTest.settings.synenter = true;
        await poll(true);
        window.syntaxExternalUnlocked();
        window.syntaxExternalUnlocked();
      });
      assert.equal(await view.locator('[data-page="external"]').isVisible(), true);
      const result = await view.evaluate(() => ({ page: app.page, focused: document.activeElement === uiTest.editor,
        connected: uiTest.editor.isConnected, value: uiTest.editor.value, enabled: app.external.enabled, writes: uiTest.calls.preferences.length }));
      assert.deepEqual(result, { page: target, focused: true, connected: true, value: target === 'presets' ? '{"DFIntBrowser":"42"}' : '#12ab3', enabled: false, writes: 0 });
    }
    assert.deepEqual(errors, []);
  } finally { await second.close(); }
});

test('all shared navigation tabs preserve FFlag, preset, GlobalSettings and Lua drafts', async page => {
  await writeSource(page, 'print("navigation draft")');
  await click(page, '[data-page="flags"]');
  await page.locator('input[data-value]').fill('unfinished flag draft');
  await click(page, '[data-page="presets"]');
  await page.waitForSelector('[data-preset="browser-saved"] input[data-control]');
  await page.locator('[data-preset="browser-saved"] input[data-control]').fill('42');
  for (const target of ['scc', 'community', 'global-settings', 'logs', 'settings', 'credits', 'external', 'flags', 'presets']) {
    await click(page, `[data-page="${target}"]`);
    await page.waitForFunction(target => app.page === target, target);
    assert.equal(await page.locator(`.navbtn[data-page="${target}"]`).getAttribute('aria-current'), 'page');
    if (target === 'flags') assert.equal(await page.locator('input[data-value]').inputValue(), 'unfinished flag draft');
    if (target === 'external') assert.equal((await state(page)).visibleSource, 'print("navigation draft")');
    if (target === 'global-settings') {
      await page.waitForSelector('[data-global-value]');
      await page.locator('[data-global-value]').fill('unfinished global draft');
    }
  }
  await page.waitForSelector('[data-preset="browser-saved"] input[data-control]');
  await page.evaluate(() => refreshPresets());
  assert.equal(await page.locator('[data-preset="browser-saved"] input[data-control]').inputValue(), '42');
  await click(page, '[data-page="global-settings"]');
  await page.evaluate(() => refreshGlobalSettings());
  assert.equal(await page.locator('[data-global-value]').inputValue(), 'unfinished global draft');
});

test('unlocked External enables only on explicit navigation and blocks duplicate in-flight enables', async page => {
  await page.evaluate(() => {
    app.settings.external_enabled = uiTest.settings.external_enabled = false;
    app.external.enabled = app.external.running = uiTest.external.enabled = uiTest.external.running = false;
    switchPage('flags');
    window.syntaxExternalUnlocked();
  });
  await page.evaluate(() => poll(true));
  assert.equal(await page.evaluate(() => uiTest.calls.preferences.length), 0);
  await page.evaluate(() => {
    const original = window.pywebview.api.save_preferences;
    window.pywebview.api.save_preferences = (...args) => {
      uiTest.calls.enableRequests = (uiTest.calls.enableRequests || 0) + 1;
      return new Promise(resolve => { uiTest.releaseEnable = async () => resolve(await original(...args)); });
    };
    switchPage('external');
  });
  assert.equal(await page.locator('#external-idle').textContent(), 'External is off');
  assert.equal(await page.evaluate(() => uiTest.calls.enableRequests || 0), 0);
  await click(page, '[data-page="external"]');
  await page.waitForFunction(() => !!uiTest.releaseEnable);
  assert.equal(await page.locator('#external-idle').textContent(), 'Opening External…');
  assert.equal(await page.locator('#external-idle').getAttribute('aria-busy'), 'true');
  await click(page, '[data-page="external"]');
  await page.evaluate(() => poll(true));
  assert.equal(await page.evaluate(() => uiTest.calls.enableRequests), 1);
  await page.evaluate(async () => { await uiTest.releaseEnable(); await preferenceQueue; });
  assert.equal(await page.locator('[data-external-tab]').count(), 6);
  assert.equal(await page.locator('[data-action="external-toggle"],[data-action="external-enable"],[data-action="external-disable"]').count(), 0);
});

if (process.env.SYNTAX_UNLOCK_KEYS) test('production SHA-256 sequence persists only after a successful storage write', async page => {
  const keys = process.env.SYNTAX_UNLOCK_KEYS.split('|');
  await page.evaluate(() => {
    localStorage.removeItem(BROWSER_PREFS_KEY);
    window.pywebview = { api: browserApi() };
    app.settings = browserPrefs();
    switchPage('settings');
  });
  assert.equal(await page.evaluate(() => Object.hasOwn(browserPrefs(), 'synenter')), false);
  for (const key of keys) await page.keyboard.press(key.toLowerCase() === 'control' ? 'Control' : key.toLowerCase() === 'enter' ? 'Enter' : key);
  await page.waitForSelector('[data-page="external"]:not([hidden])');
  assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem(BROWSER_PREFS_KEY)).synenter), true);
  await page.evaluate(async () => {
    await preferenceQueue;
    localStorage.removeItem(BROWSER_PREFS_KEY);
    delete app.settings.synenter;
    switchPage('settings');
    window.uiStorageDescriptor = Object.getOwnPropertyDescriptor(window, 'localStorage');
    Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: () => null, setItem: () => { throw new Error('storage is full'); } } });
  });
  for (const key of keys) await page.keyboard.press(key.toLowerCase() === 'control' ? 'Control' : key.toLowerCase() === 'enter' ? 'Enter' : key);
  await page.evaluate(() => preferenceQueue);
  assert.equal(await page.locator('[data-page="external"]').isVisible(), false);
  assert.equal(await page.evaluate(() => Object.hasOwn(app.settings, 'synenter')), false);
  assert.match(await page.locator('#toasts').textContent(), /storage.*unavailable/);
  await page.evaluate(() => { Object.defineProperty(window, 'localStorage', window.uiStorageDescriptor); });
});

test('real packaged Worker executes through DOM controls and escapes output', async page => {
  await writeSource(page, 'print("<img src=x onerror=alert(1)>", 6 * 7)\nwarn("browser warning")');
  await click(page, '[data-lua-action="execute"]');
  await terminal(page);
  const result = await state(page);
  assert.equal(result.state, 'completed', JSON.stringify(result));
  assert.equal(result.status, 'Completed');
  assert.equal(result.executeDisabled, false);
  assert.equal(result.stopDisabled, true);
  assert.deepEqual(result.output, [
    { kind: 'print', text: '<img src=x onerror=alert(1)>\t42' },
    { kind: 'warn', text: 'browser warning' },
  ]);
  assert.equal(await page.evaluate(() => document.querySelectorAll('#lua-output img').length), 0);
  assert.equal(result.calls.runtime, 1);
  cleaned(result);
});

test('real Worker performs an asynchronous external RPC through page bridge', async page => {
  await writeSource(page, 'print(game.Name)');
  await click(page, '[data-lua-action="execute"]');
  await terminal(page);
  const result = await state(page);
  assert.equal(result.state, 'completed', JSON.stringify(result));
  assert(result.calls.rpc.some(call => call.op === 'root' && call.key === 'game'));
  assert(result.output.some(line => /Game/.test(line.text)), JSON.stringify(result));
  assert(result.calls.rpc.some(call => call.op === 'release'));
  cleaned(result);
});

test('Lua editor input, indentation, Ctrl+Enter, clear and rerender preserve source', async page => {
  await writeSource(page, 'print(21 * 2)');
  await page.evaluate(() => {
    const editor = document.getElementById('lua-source');
    editor.setSelectionRange(0, 0);
    editor.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
    document.querySelector('[data-external-tab="explorer"]').click();
    document.querySelector('[data-external-tab="lua"]').click();
  });
  assert.equal((await state(page)).visibleSource, '    print(21 * 2)');
  await page.evaluate(() => document.getElementById('lua-source').dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true })));
  await terminal(page);
  assert.equal((await state(page)).output[0]?.text, '42');
  await click(page, '[data-lua-action="clear-output"]');
  assert.equal(await page.evaluate(() => document.getElementById('lua-output').textContent), 'No output');
  await click(page, '[data-lua-action="clear"]');
  assert.equal((await state(page)).visibleSource, '');
});

test('execution errors render in DOM and next execution recovers', async page => {
  await writeSource(page, 'error("DOM failure sentinel")');
  await click(page, '[data-lua-action="execute"]');
  await terminal(page);
  const failed = await state(page);
  assert.equal(failed.state, 'error', JSON.stringify(failed));
  assert.match(failed.status, /DOM failure sentinel/);
  assert.equal(failed.executeDisabled, false);
  assert.equal(failed.stopDisabled, true);
  assert.match(await page.evaluate(() => document.getElementById('lua-output').textContent), /DOM failure sentinel/);
  cleaned(failed);
  await writeSource(page, 'print("recovered")');
  await click(page, '[data-lua-action="execute"]');
  await terminal(page);
  assert.equal((await state(page)).state, 'completed');
});

test('Stop terminates a real CPU loop, rejects stale messages and permits restart', async page => {
  await writeSource(page, 'print("started")\nwhile true do end');
  await click(page, '[data-lua-action="execute"]');
  await page.waitForFunction(() => luaModel.current.output.length === 1);
  await page.evaluate(() => {
    uiTest.oldWorkerHandler = luaModel.worker.onmessage;
    uiTest.oldJob = luaModel.current.id;
  });
  await click(page, '[data-lua-action="stop"]');
  const stopped = await state(page);
  assert.equal(stopped.state, 'cancelled', JSON.stringify(stopped));
  assert.equal(stopped.status, 'Stopped');
  assert.equal(stopped.executeDisabled, false);
  assert.equal(stopped.stopDisabled, true);
  cleaned(stopped);
  await writeSource(page, 'print("next job")');
  await click(page, '[data-lua-action="execute"]');
  await terminal(page);
  await page.evaluate(() => uiTest.oldWorkerHandler({ data: {
    type: 'error', job: uiTest.oldJob, error: 'stale old job',
  } }));
  const next = await state(page);
  assert.equal(next.state, 'completed', JSON.stringify(next));
  assert.deepEqual(next.output, [{ kind: 'print', text: 'next job' }]);
  assert.equal(next.calls.runtime, 1, 'runtime should be cached across execution');
});

test('ten-second UI timeout terminates a real Worker and allows retry', async page => {
  await writeSource(page, 'print("started")\nwhile true do end');
  const started = Date.now();
  await click(page, '[data-lua-action="execute"]');
  await page.waitForFunction(() => luaModel.current.output.length === 1);
  await terminal(page);
  const elapsed = Date.now() - started;
  const result = await state(page);
  assert.equal(result.state, 'error', JSON.stringify(result));
  assert.equal(result.status, 'Lua execution timed out');
  assert(elapsed >= 9500 && elapsed < 15000, `timeout elapsed ${elapsed}ms`);
  assert.equal(result.executeDisabled, false);
  assert.equal(result.stopDisabled, true);
  cleaned(result);
  await writeSource(page, 'print("after timeout")');
  await click(page, '[data-lua-action="execute"]');
  await terminal(page);
  assert.equal((await state(page)).state, 'completed');
});

test('Stop while runtime is queued ignores its later successful response', async page => {
  await page.evaluate(() => {
    window.pywebview.api.get_lua_runtime = () => new Promise(resolve => {
      uiTest.releaseRuntime = async () => resolve(await window.packagedLuaAssets());
    });
    uiTest.pendingRun = runLuaAction('execute');
  });
  assert.equal((await state(page)).state, 'queued');
  await click(page, '[data-lua-action="stop"]');
  await page.evaluate(async () => { await uiTest.releaseRuntime(); await uiTest.pendingRun; });
  const result = await state(page);
  assert.equal(result.state, 'cancelled', JSON.stringify(result));
  assert.equal(result.status, 'Stopped');
  cleaned(result);
});

test('Stop while runtime is queued ignores its later failed response', async page => {
  await page.evaluate(() => {
    window.pywebview.api.get_lua_runtime = () => new Promise(resolve => {
      uiTest.releaseRuntime = () => resolve({ ok: false, error: 'late runtime failure' });
    });
    uiTest.pendingRun = runLuaAction('execute');
  });
  await click(page, '[data-lua-action="stop"]');
  await page.evaluate(async () => { uiTest.releaseRuntime(); await uiTest.pendingRun; });
  const result = await state(page);
  assert.equal(result.status, 'Stopped', JSON.stringify(result));
  assert.equal(result.error, '');
  cleaned(result);
});

test('delayed RPC result after Stop cannot resurrect its terminated Worker', async page => {
  await page.evaluate(() => {
    const original = window.pywebview.api.lua_external_call;
    window.pywebview.api.lua_external_call = call => {
      if (call.op !== 'root') return original(call);
      uiTest.calls.rpc.push(call);
      return new Promise(resolve => { uiTest.releaseRpc = () => resolve({
        ok: true, value: { kind: 'instance', ref: 1, name: 'Late Game', class: 'DataModel' },
      }); });
    };
  });
  await writeSource(page, 'print(game.Name)');
  await click(page, '[data-lua-action="execute"]');
  await page.waitForFunction(() => !!uiTest.releaseRpc);
  await click(page, '[data-lua-action="stop"]');
  await page.evaluate(async () => { uiTest.releaseRpc(); await Promise.resolve(); await Promise.resolve(); });
  const result = await state(page);
  assert.equal(result.state, 'cancelled', JSON.stringify(result));
  assert.deepEqual(result.output, []);
  cleaned(result);
});

test('Open and Save use bridge payload and cancelled dialogs preserve the editor', async page => {
  await click(page, '[data-lua-action="open"]');
  await page.waitForFunction(() => !luaModel.busy);
  let result = await state(page);
  assert.equal(result.visibleSource, 'print("opened")');
  assert.equal(result.visibleName, 'opened.luau');
  await writeSource(page, 'print("save me")');
  await click(page, '[data-lua-action="save"]');
  await page.waitForFunction(() => !luaModel.busy);
  result = await state(page);
  assert.deepEqual(result.calls.files[1], { action: 'save', source: 'print("save me")', name: 'opened.luau' });
  assert.equal(result.visibleName, 'saved.luau');
  await page.evaluate(() => {
    window.pywebview.api.load_lua_script = async () => ({ ok: false, cancelled: true });
    window.pywebview.api.save_lua_script = async () => ({ ok: false, cancelled: true });
  });
  for (const action of ['open', 'save']) {
    await click(page, `[data-lua-action="${action}"]`);
    await page.waitForFunction(() => !luaModel.busy);
    result = await state(page);
    assert.equal(result.visibleSource, 'print("save me")');
    assert.equal(result.visibleName, 'saved.luau');
    assert.equal(result.error, '');
  }
});

test('file failures display error, unlock controls and allow subsequent Open', async page => {
  await page.evaluate(() => {
    uiTest.originalOpen = window.pywebview.api.load_lua_script;
    window.pywebview.api.load_lua_script = async () => ({ ok: false, error: 'File fixture denied' });
  });
  await click(page, '[data-lua-action="open"]');
  await page.waitForFunction(() => !luaModel.busy);
  assert.equal((await state(page)).status, 'File fixture denied');
  assert.equal(await page.evaluate(() => document.querySelector('[data-lua-action="open"]').disabled), false);
  await page.evaluate(() => { window.pywebview.api.load_lua_script = uiTest.originalOpen; });
  await click(page, '[data-lua-action="open"]');
  await page.waitForFunction(() => !luaModel.busy);
  assert.equal((await state(page)).visibleName, 'opened.luau');
});

test('delayed Open updates the current editor after leaving and returning to Lua', async page => {
  await writeSource(page, 'print("old editor")');
  await page.evaluate(() => {
    window.pywebview.api.load_lua_script = () => new Promise(resolve => {
      uiTest.releaseOpen = () => resolve({ ok: true, source: 'print("loaded file")', name: 'loaded.luau' });
    });
    uiTest.pendingOpen = runLuaAction('open');
    document.querySelector('[data-external-tab="explorer"]').click();
    document.querySelector('[data-external-tab="lua"]').click();
  });
  await page.evaluate(async () => { uiTest.releaseOpen(); await uiTest.pendingOpen; });
  const result = await state(page);
  await click(page, '[data-lua-action="save"]');
  await page.waitForFunction(() => !luaModel.busy);
  result.savedFile = (await state(page)).calls.files.at(-1);
  assert.equal(result.visibleName, 'loaded.luau');
  assert.equal(result.visibleSource, result.source, JSON.stringify(result));
  assert.equal(result.visibleSource, 'print("loaded file")');
  assert.deepEqual(result.savedFile, { action: 'save', source: 'print("loaded file")', name: 'loaded.luau' });
});

test('running result survives ordinary tab/page navigation without replacing other DOM', async page => {
  await writeSource(page, 'task.wait(0.3)\nprint("after navigation")');
  await click(page, '[data-lua-action="execute"]');
  await page.evaluate(() => switchPage('settings'));
  await terminal(page);
  assert.equal(await page.evaluate(() => app.page), 'settings');
  assert.equal(await page.evaluate(() => document.querySelectorAll('#lua-source,#lua-output').length), 0);
  await page.evaluate(() => switchPage('external'));
  const result = await state(page);
  assert.equal(result.state, 'completed', JSON.stringify(result));
  assert.equal(result.output[0]?.text, 'after navigation');
  assert.equal(result.visibleSource, 'task.wait(0.3)\nprint("after navigation")');
});

test('saving External off cancels a running Lua Worker without a Disable button', async page => {
  await writeSource(page, 'print("started")\nwhile true do task.wait(0.1) end');
  await click(page, '[data-lua-action="execute"]');
  await page.waitForFunction(() => luaModel.current.output.length === 1);
  assert.equal(await page.locator('[data-action="external-disable"]').count(), 0);
  await page.evaluate(() => savePreferences({ external_enabled: false }));
  const result = await state(page);
  assert.equal(result.external.enabled, false);
  assert.equal(result.external.running, false);
  assert.equal(result.state, 'cancelled', JSON.stringify(result));
  await page.waitForFunction(() => app.page === 'flags');
  assert.equal(await page.locator('[data-page="external"]').isVisible(), true);
  cleaned(result);
});

test('External disabled by a fresh state poll cancels running Lua', async page => {
  await writeSource(page, 'print("started")\nwhile true do task.wait(0.1) end');
  await click(page, '[data-lua-action="execute"]');
  await page.waitForFunction(() => luaModel.current.output.length === 1);
  await page.evaluate(async () => {
    uiTest.external.enabled = uiTest.external.running = false;
    await poll(true);
  });
  const result = await state(page);
  assert.equal(result.state, 'cancelled', JSON.stringify(result));
  cleaned(result);
});

test('Ctrl+Enter honors the disabled Execute state when External is not running', async page => {
  await page.evaluate(() => {
    uiTest.external.running = app.external.running = false;
    updateLuaControls();
  });
  assert.equal((await state(page)).executeDisabled, true);
  await click(page, '[data-lua-action="execute"]');
  assert.equal((await state(page)).calls.runtime, 0);
  await page.evaluate(() => document.getElementById('lua-source').dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true })));
  await terminal(page);
  const result = await state(page);
  assert.equal(result.calls.runtime, 0, JSON.stringify(result));
  assert.equal(result.state, 'idle');
});

test('late External view response after navigation does not change the current model', async page => {
  await page.evaluate(() => {
    stopExternalView();
    window.pywebview.api.get_external_view = (revision, active) => active ? new Promise(resolve => {
      uiTest.releaseView = () => resolve({ ok: true, revision: 'late', data: {
        snapshot: { ...uiTest.snapshot, message: 'stale view result' },
      } });
    }) : Promise.resolve({ ok: true });
    startExternalView();
    switchPage('settings');
  });
  await page.evaluate(async () => { uiTest.releaseView(); await Promise.resolve(); await Promise.resolve(); });
  const result = await page.evaluate(() => ({ page: app.page, message: externalModel.snapshot.message, view: externalView }));
  assert.equal(result.page, 'settings');
  assert.equal(result.message, 'Waiting for Roblox');
  assert.equal(result.view, null);
});

async function main() {
  const { firefox } = findPlaywright();
  const executablePath = findFirefox(firefox);
  const browser = await firefox.launch({ headless: true, executablePath });
  const results = [];
  console.log('Headless Firefox: ' + executablePath);
  try {
    if (args.includes('--smoke')) {
      const page = await browser.newPage({ viewport: { width: 1240, height: 800 } });
      try {
        const errors = [];
        page.on('pageerror', error => errors.push(String(error)));
        await page.goto(pathToFileURL(path.join(project, 'ui.html')).href);
        await page.waitForFunction(() => app.ready);
        const smoke = await page.evaluate(fs.readFileSync(path.join(__dirname, 'ui-smoke.js'), 'utf8'));
        assert.deepEqual(errors, []);
        console.log(`PASS existing ui-smoke.js (${smoke.passed} assertions)`);
      } finally { await page.close(); }
    }
    for (const { name, body } of tests.filter(test => test.name.toLowerCase().includes(filter.toLowerCase()))) {
      const context = await browser.newContext({ viewport: { width: 1240, height: 800 } });
      const page = await context.newPage();
      const errors = [];
      const started = Date.now();
      page.on('pageerror', error => errors.push(String(error)));
      try {
        await prepare(page);
        await body(page);
        assert.deepEqual(errors, [], 'Unexpected browser page errors');
        if (screenshots) {
          fs.mkdirSync(screenshots, { recursive: true });
          await page.screenshot({ path: path.join(screenshots, name.replace(/[^a-z0-9]+/gi, '-').slice(0, 100) + '.png'), fullPage: true, animations: 'disabled' });
        }
        results.push({ name, passed: true, milliseconds: Date.now() - started });
        console.log(`PASS ${name} (${Date.now() - started}ms)`);
      } catch (error) {
        results.push({ name, passed: false, milliseconds: Date.now() - started, error: error.message, pageErrors: errors });
        console.log(`FAIL ${name}\n${error.message}`);
      } finally { await context.close(); }
    }
  } finally { await browser.close(); }
  const passed = results.filter(result => result.passed).length;
  const failed = results.length - passed;
  console.log(JSON.stringify({ passed, failed, results }, null, 2));
  if (failed) process.exitCode = 1;
}

main().catch(error => { console.error(error); process.exitCode = 1; });
