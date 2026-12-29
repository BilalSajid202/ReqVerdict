/** Runs the suite inside real VS Code windows with a private profile. CODE_PATH selects another build. */
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const extension = path.resolve(__dirname, '..');
const root = path.resolve(extension, '..');
const bin = path.join(root, '.venv', process.platform === 'win32' ? 'Scripts' : 'bin');
const exe = name => path.join(bin, process.platform === 'win32' ? `${name}.exe` : name);
const code = process.env.CODE_PATH ?? ['E:/Microsoft VS Code/Code.exe', `${process.env.LOCALAPPDATA}/Programs/Microsoft VS Code/Code.exe`, '/usr/share/code/code',
  '/Applications/Visual Studio Code.app/Contents/MacOS/Electron'].find(p => fs.existsSync(p));
if (!code) { console.error('Set CODE_PATH to a VS Code executable.'); process.exit(2); }

const scenarios = {
  trusted: { projects: ['alpha', 'beta'], args: ['--disable-workspace-trust'] },
  editing: { projects: ['alpha'], args: ['--disable-workspace-trust'] },
  restricted: { projects: ['alpha', 'beta'], args: [] },
};

function launch(name, { projects, args }) {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), `rv-${name}-`));
  const env = { ...process.env, REQVERDICT_HOME: path.join(base, 'home'), RV_SCENARIO: name, RV_RESULT: path.join(base, 'result.txt') };
  for (const key of Object.keys(env)) { if (/^(ELECTRON_|VSCODE_|CLAUDE|CODEX|AI_AGENT|CURSOR|GEMINI)/.test(key)) { delete env[key]; } }
  const made = spawnSync(exe('python'), [path.join(__dirname, 'fixtures.py'), base, ...projects], { env, encoding: 'utf8' });
  if (made.status !== 0) { throw new Error(made.stderr); }
  const user = path.join(base, 'user', 'User');
  fs.mkdirSync(user, { recursive: true });
  fs.writeFileSync(path.join(user, 'settings.json'), JSON.stringify({
    'reqverdict.corePath': exe('reqverdict'), 'security.workspace.trust.startupPrompt': 'never', 'security.workspace.trust.banner': 'never', 'telemetry.telemetryLevel': 'off',
    'update.mode': 'none', 'extensions.autoUpdate': false, 'workbench.enableExperiments': false, 'workbench.startupEditor': 'none', 'files.autoSave': 'off',
  }));
  const workspace = path.join(base, 'test.code-workspace');
  fs.writeFileSync(workspace, JSON.stringify({ folders: projects.map(p => ({ path: p })) }));
  return new Promise(resolve => {
    const child = spawn(code, [workspace, `--extensionDevelopmentPath=${extension}`, `--extensionTestsPath=${path.join(__dirname, 'suite.js')}`, `--user-data-dir=${path.join(base, 'user')}`,
      `--extensions-dir=${path.join(base, 'extensions')}`, '--disable-gpu', '--skip-welcome', '--skip-release-notes', '--no-sandbox', ...args], { env, stdio: 'ignore' });
    const timer = setTimeout(() => child.kill(), 150_000);
    child.on('exit', status => {
      clearTimeout(timer);
      const text = fs.existsSync(env.RV_RESULT) ? fs.readFileSync(env.RV_RESULT, 'utf8') : 'The suite wrote no result.\n';
      console.log(`${name}: ${status === 0 ? 'passed' : 'FAILED'}\n${text}`);
      fs.rmSync(base, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 });
      resolve(status === 0 && text.includes('done'));
    });
  });
}

module.exports = { code, exe, extension, root };
if (require.main === module) {
  const wanted = process.argv.slice(2);
  Promise.all(Object.entries(scenarios).filter(([n]) => !wanted.length || wanted.includes(n)).map(([n, s]) => launch(n, s)))
    .then(all => process.exit(all.every(Boolean) ? 0 : 1), error => { console.error(error); process.exit(1); });
}
