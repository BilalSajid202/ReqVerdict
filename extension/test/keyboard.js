/** Uses the views with the keyboard only and reads what a screen reader is given (NF-05, VS-07). SHOTS=<folder> also saves pictures. */
const assert = require('node:assert/strict');
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { code, exe, extension } = require('./run.js');

const PORT = 9357;
const CODES = { Enter: 13, Escape: 27, ArrowDown: 40, ArrowRight: 39, Home: 36, F1: 112, ContextMenu: 93 };
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(check, what, ms = 30000) {
  for (const start = Date.now(); Date.now() - start < ms; await sleep(150)) { const value = await check(); if (value) { return value; } }
  throw new Error(`Timed out: ${what}`);
}

async function connect() {
  const page = await until(async () => {
    try { return (await (await fetch(`http://127.0.0.1:${PORT}/json`)).json()).find(t => t.type === 'page' && t.url.includes('workbench')); } catch { return undefined; }
  }, 'the window', 60000);
  const socket = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise(r => { socket.onopen = r; });
  const waiting = new Map();
  let id = 0;
  socket.onmessage = m => { const d = JSON.parse(m.data); waiting.get(d.id)?.(d.result ?? {}); waiting.delete(d.id); };
  return (method, params = {}) => new Promise(r => { waiting.set(++id, r); socket.send(JSON.stringify({ id, method, params })); });
}

async function walk(send, project) {
  const page = async text => (await send('Runtime.evaluate', { expression: text, returnByValue: true })).result?.value;
  const key = async name => {
    const event = { key: name, code: name, windowsVirtualKeyCode: CODES[name], ...(name === 'Enter' ? { text: '\r' } : {}) };
    await send('Input.dispatchKeyEvent', { type: event.text ? 'keyDown' : 'rawKeyDown', ...event });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', ...event });
    await sleep(120);
  };
  const shot = async name => { if (process.env.SHOTS) { fs.writeFileSync(path.join(process.env.SHOTS, `${name}.png`), Buffer.from((await send('Page.captureScreenshot')).data, 'base64')); } };
  const command = async text => {
    await key('F1');
    await until(() => page(`document.activeElement?.closest('.quick-input-widget') !== null`), 'the command palette');
    await send('Input.insertText', { text });
    await until(() => page(`[...document.querySelectorAll('.quick-input-list .monaco-list-row.focused')].some(e => e.innerText.includes(${JSON.stringify(text)}))`), text);
    await key('Enter');
    await sleep(400);
  };
  /** Role, name and level of the focused item, as an assistive program gets them. */
  const focused = () => page(`(() => { let e = document.activeElement; const d = e?.getAttribute('aria-activedescendant'); e = (d && document.getElementById(d)) || e;
    return [e?.getAttribute('role'), e?.getAttribute('aria-label') ?? '', e?.getAttribute('aria-level')].join(' | '); })()`);
  const status = () => page(`[...document.querySelectorAll('.statusbar-item')].map(e => e.ariaLabel || e.innerText).find(t => t.includes('ReqVerdict')) ?? ''`);
  const tab = () => page(`document.querySelector('.tab.active')?.ariaLabel ?? ''`);
  const enter = async view => {
    for (let attempt = 0; attempt < 4; attempt++) { // The first command may only open the panel.
      await command(`ReqVerdict: Focus on ${view} View`);
      for (let i = 0; i < 6 && !(await focused()).startsWith('treeitem'); i++) { await key('ArrowDown'); }
      if ((await focused()).startsWith('treeitem')) { break; }
    }
    await key('Home');
  };
  const items = async view => {
    await enter(view);
    const seen = [];
    for (let item = await focused(); item !== seen.at(-1) && seen.length < 60; item = await focused()) { seen.push(item); await key('ArrowRight'); await key('ArrowDown'); }
    for (const item of seen) { assert.match(item, /^treeitem \| \S.* \| [1-9]$/, view); }
    return seen;
  };
  const goto = async text => { for (let i = 0; i < 60; i++) { if ((await focused()).includes(text)) { return; } await key('ArrowDown'); } throw new Error(`No item ${text}`); };

  await send('Emulation.setFocusEmulationEnabled', { enabled: true });
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 900, deviceScaleFactor: 1, mobile: false });
  await until(async () => /FAILED/.test(await status()), 'the verdict in the status bar');

  let count = 0;
  for (const [view, expected] of [['Requirements', /BR-004: FAILED/], ['Rule Conflicts', /No findings/], ['Test Evidence', /amount_cents 10001: fail/], ['Release Readiness', /Verdict: FAILED/], ['Reports', /Export CSV/]]) {
    const seen = await items(view);
    assert.match(seen.join('\n'), expected);
    count += seen.length;
  }
  await shot('views');
  console.log(`${count} items in 5 views read as text with their level`);

  await enter('Requirements');
  await goto('R-02:');
  await key('Enter');
  await until(async () => /Discounts!A3:K3/.test(await tab()), 'the source page');
  await shot('source');
  await enter('Test Evidence');
  await goto('amount_cents 10001');
  await key('Enter');
  await until(async () => /discount\.py/.test(await tab()), 'the code');
  await shot('code');
  await enter('Requirements');
  await key('ContextMenu');
  await until(async () => /menuitem/.test(await focused()) || page(`document.querySelector('.monaco-menu-container, .context-view .monaco-menu') !== null`), 'the context menu');
  await key('Escape');
  console.log('source, code and context menu reached with the keyboard');

  await enter('Reports');
  await goto('Export CSV');
  await key('Enter');
  await until(() => page(`document.activeElement?.matches('.quick-input-widget input')`), 'the file name question');
  await key('Enter');
  await until(() => page(`document.querySelector('.monaco-dialog-box') !== null`), 'the confirmation');
  assert.match(await page(`document.querySelector('.monaco-dialog-box').innerText`), /Write/);
  await shot('confirm');
  const target = path.join(project, 'reports');
  for (let i = 0; i < 6 && !/^Write/.test(await page(`document.activeElement?.innerText ?? ''`)); i++) { await key('ArrowRight'); }
  await key('Enter');
  await until(() => fs.existsSync(target) && fs.readdirSync(target).some(f => f.endsWith('.csv')), 'the written report');
  console.log('a report was exported with the keyboard');

  const { nodes } = await send('Accessibility.getFullAXTree');
  const controls = nodes.filter(n => !n.ignored && ['button', 'treeitem', 'link', 'checkbox', 'tab', 'menuitem', 'textbox', 'tree'].includes(n.role?.value));
  assert.ok(controls.length > 30);
  assert.deepEqual(controls.filter(n => !n.name?.value).map(n => n.role.value), []);
  console.log(`${controls.length} controls in the window, none without a name`);
}

(async () => {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'rv-keys-'));
  const env = { ...process.env, REQVERDICT_HOME: path.join(base, 'home') };
  for (const name of Object.keys(env)) { if (/^(ELECTRON_|VSCODE_|CLAUDE|CODEX|AI_AGENT|CURSOR|GEMINI)/.test(name)) { delete env[name]; } }
  const project = path.join(base, 'alpha');
  const made = spawnSync(exe('python'), [path.join(__dirname, 'fixtures.py'), base, 'alpha'], { env, encoding: 'utf8' });
  assert.equal(made.status, 0, made.stderr);
  assert.equal(spawnSync(exe('reqverdict'), ['run', '--profile', 'local'], { cwd: project, env }).status, 1);
  fs.mkdirSync(path.join(base, 'user', 'User'), { recursive: true });
  fs.writeFileSync(path.join(base, 'user', 'User', 'settings.json'), JSON.stringify({
    'reqverdict.corePath': exe('reqverdict'), 'telemetry.telemetryLevel': 'off', 'update.mode': 'none', 'extensions.autoUpdate': false, 'workbench.enableExperiments': false,
    'workbench.startupEditor': 'none', 'editor.accessibilitySupport': 'on', 'window.dialogStyle': 'custom', 'window.menuStyle': 'custom', 'chat.disableAIFeatures': true,
  }));
  const child = spawn(code, [project, `--extensionDevelopmentPath=${extension}`, `--user-data-dir=${path.join(base, 'user')}`, `--extensions-dir=${path.join(base, 'extensions')}`,
    '--disable-workspace-trust', '--disable-gpu', '--no-sandbox', '--skip-welcome', '--skip-release-notes', '--force-renderer-accessibility', `--remote-debugging-port=${PORT}`], { env, stdio: 'ignore' });
  let send;
  let failed;
  try { send = await connect(); await walk(send, project); } catch (error) {
    failed = error;
    if (send && process.env.SHOTS) { fs.writeFileSync(path.join(process.env.SHOTS, 'failed.png'), Buffer.from((await send('Page.captureScreenshot')).data, 'base64')); }
  }
  if (send) { await Promise.race([send('Browser.close'), sleep(3000)]); await sleep(1500); }
  child.kill();
  console.log(failed ? `keyboard: FAILED\n${failed.stack}` : 'keyboard: passed');
  fs.rmSync(base, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 });
  process.exit(failed ? 1 : 0);
})();
