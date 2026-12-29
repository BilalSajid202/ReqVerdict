/** Runs inside the VS Code extension host. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vscode = require('vscode');

const log = [];
const note = text => { log.push(text); fs.writeFileSync(process.env.RV_RESULT, log.join('\n') + '\n'); };
let report = () => '';
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(check, what, ms = 20000) {
  const start = Date.now();
  while (!(await check())) { if (Date.now() - start > ms) { throw new Error(`Timed out: ${what}. ${report()}`); } await sleep(25); }
  return Date.now() - start;
}
/** Answer dialogs without a person. `asked` records what the user would have seen. */
function answer(answers) {
  const asked = [];
  for (const name of ['showQuickPick', 'showInputBox', 'showWarningMessage', 'showInformationMessage', 'showErrorMessage', 'showOpenDialog']) {
    vscode.window[name] = async (first, ...rest) => {
      asked.push({ name, first: await first, rest });
      const reply = answers[name];
      return typeof reply === 'function' ? reply(await first, ...rest) : reply;
    };
  }
  return asked;
}
const run = (name, ...args) => vscode.commands.executeCommand(`reqverdict.${name}`, ...args);
const flat = nodes => nodes.flatMap(n => [n, ...flat(n.children)]);
const text = nodes => flat(nodes).map(n => `${n.label} | ${n.description}`).join('\n');
const folder = name => vscode.workspace.workspaceFolders.find(f => f.name === name);
const file = (name, rel) => vscode.Uri.joinPath(folder(name).uri, rel);

async function trusted(x) {
  const c = x.controller;
  await x.opened;
  assert.equal(c.status, 'choose');
  assert.equal(x.Core.launches, 0);
  assert.equal(text(x.views.roots.requirements), '');
  const pick = name => answer({ showQuickPick: items => items.find(i => i.label === name) });
  pick('alpha');
  await run('selectProject');
  assert.equal(c.status, 'ready');
  assert.equal(c.historical, false);
  assert.equal(c.state.evaluation.verdict, 'INCOMPLETE');
  note('multi-root project choice');

  let asked = answer({});
  const results = await run('runAll');
  assert.deepEqual(asked.filter(a => a.name === 'showErrorMessage'), []);
  assert.equal(Object.values(results).filter(v => v === 'passed').length, 8, JSON.stringify(results));
  assert.equal(Object.values(results).filter(v => v === 'failed').length, 2);
  const project = [...x.commands.testing.tests.items][0][1];
  const requirement = project.children.get(`${project.id}\nBR-004`);
  const criterion = requirement.children.get(`${requirement.id}\nAC-01`);
  assert.equal(criterion.children.size, 10);
  assert.equal(Object.keys(await run('runSelected', { target: { select: 'BR-004/AC-01' } })).length, 10);
  await run('runAll');
  note('Test Explorer hierarchy and outcomes');

  const found = x.problems.collection.get(file('alpha', 'services/discount.py'));
  assert.equal(found.length, 2);
  assert.match(found[0].message, /10001.*must give 1000, but the code gave 0/);
  const source = (await vscode.workspace.openTextDocument(file('alpha', 'services/discount.py'))).lineAt(found[0].range.start.line).text;
  assert.match(source, /def calculate_discount/);
  const shown = text(x.views.roots.requirements) + text(x.views.roots.evidence) + text(x.views.roots.readiness);
  for (const part of ['BR-004 | FAILED', 'RULE_MISMATCH', 'Verdict | FAILED', 'Baseline | BL-', 'Snapshot | ', 'Network mode | offline', 'Latest run | RUN-']) { assert.ok(shown.includes(part), `${part}\n${shown}`); }
  assert.ok(flat(Object.values(x.views.roots).flat()).every(n => n.accessibilityInformation.label.length > 0));
  note('diagnostics and text labels');

  const cases = flat(x.views.roots.evidence).filter(n => /, C-/.test(n.description));
  assert.deepEqual(cases.slice(0, 3).map(n => n.description.split(',')[0]), ['fail', 'fail', 'pass']); // Failures come first.
  const node = cases.find(n => n.label === 'amount_cents 10001');
  // A click and Enter run exactly the command and arguments that the item carries.
  const click = n => vscode.commands.executeCommand(n.command.command, ...n.command.arguments);
  asked = answer({});
  await click(flat(x.views.roots.requirements).find(n => n.label === 'R-02'));
  assert.match(x.navigation.html, /R-02/);
  await click(node);
  assert.ok(vscode.window.activeTextEditor.document.uri.fsPath.endsWith('discount.py'));
  for (const n of flat(Object.values(x.views.roots).flat()).filter(n => n.command && n.command.command !== 'reqverdict.export')) { await click(n); }
  assert.deepEqual(asked, []);
  await run('openSource', node);
  assert.match(x.navigation.html, /Discounts!A3:K3/);
  assert.match(x.navigation.html, /3 \(cited row\)/);
  assert.match(x.navigation.html, /default-src 'none'/);
  assert.ok(!/<script|https?:/i.test(x.navigation.html));
  await run('openCode', node);
  assert.ok(vscode.window.activeTextEditor.document.uri.fsPath.endsWith('discount.py'));
  assert.equal(vscode.window.activeTextEditor.selection.start.line, found[0].range.start.line);
  asked = answer({});
  await run('openSource', { target: { source: { file: 'BRD.json', places: [{ pointer: '/requirements/0' }], title: 'BR-9' } } });
  assert.match(asked[0].first, /No exact line was recorded/);
  note('navigation');

  asked = answer({ showInputBox: 'reports/out.json', showWarningMessage: 'Write' });
  await run('export', 'json');
  assert.ok(asked.find(a => a.name === 'showWarningMessage').rest[0].detail.includes(path.join(folder('alpha').uri.fsPath, 'reports', 'out.json')));
  const report = fs.readFileSync(file('alpha', 'reports/out.json').fsPath, 'utf8');
  assert.ok(report.includes('(masked)') && !report.includes('10001"'));
  asked = answer({ showInputBox: '../out.json', showWarningMessage: 'Write' });
  await run('export', 'json');
  assert.match(asked.at(-1).first, /outside the project/);
  assert.ok(!fs.existsSync(path.join(folder('alpha').uri.fsPath, '..', 'out.json')));
  note('export');

  const alpha = c.state.evaluation;
  pick('beta');
  await run('selectProject');
  assert.equal(c.root.name, 'beta');
  assert.equal(c.state.evaluation.baseline, null);
  assert.ok(!text(Object.values(x.views.roots).flat()).includes(alpha.baseline));
  assert.equal(x.problems.collection.get(file('alpha', 'services/discount.py'))?.length ?? 0, 0);
  assert.match(text(x.views.roots.requirements), /BR-004 \| REVIEW[^]*NO_BASELINE/);
  asked = answer({});
  await run('runAll');
  assert.match(asked.at(-1).first, /No execution profile has been reviewed/);
  for (const name of ['alpha', 'beta']) { // Switching during a refresh must still load the new project.
    pick(name);
    const call = c.core.call.bind(c.core);
    let asked = false;
    c.core.call = async (method, params) => {
      const first = method === 'project.state' && !asked;
      asked ||= first;
      try { return await call(method, params); } finally { if (first) { await until(() => c.again, 'the second refresh to wait'); } }
    };
    void c.refresh();
    await run('selectProject');
    c.core.call = call;
    assert.deepEqual([c.root.name, c.status, c.historical, c.state?.evaluation.project], [name, 'ready', false, name], c.problem);
  }
  note('workspace isolation');

  asked = answer({ showOpenDialog: [file('beta', 'BRD.xlsx')], showQuickPick: items => items, showWarningMessage: 'Save' });
  await run('import');
  assert.deepEqual(c.state.draft.map(d => d.id), ['BR-004', 'BR-005'], JSON.stringify(asked.map(a => a.first)));
  assert.ok(asked.at(-1).rest[0].detail.includes('.reqverdict'));
  await run('previewCases');
  assert.match(vscode.window.activeTextEditor.document.getText(), /Nothing was run/);
  asked = answer({ showQuickPick: items => items[0], showWarningMessage: 'Save' });
  await run('map', { target: { criterion: 'BR-005/AC-01' } });
  assert.match(fs.readFileSync(file('beta', '.reqverdict/bindings.json').fsPath, 'utf8'), /services.shipping:shipping_fee/);
  note('import, preview and mapping');

  asked = answer({});
  await run('approveRules');
  const terminal = await (async () => { await until(() => vscode.window.terminals.some(t => t.name.includes('Approve rules')), 'terminal'); return vscode.window.terminals.find(t => t.name.includes('Approve rules')); })();
  await terminal.processId;
  await sleep(2500);
  for (const line of ['Ana', 'business-analyst', 'checked', 'reject']) { terminal.sendText(line); await sleep(400); }
  await until(() => terminal.exitStatus !== undefined, 'the approval terminal to end');
  assert.equal(terminal.exitStatus.code, 3); // The rejection was recorded by a real terminal session.
  assert.equal(c.state.evaluation.baseline, null);
  note('approval happens only in a terminal');
}

/** A fake model server on loopback stands in for a provider. */
async function assistance(x) {
  const http = require('node:http');
  const seen = [];
  const server = http.createServer((request, response) => {
    const parts = [];
    request.on('data', p => parts.push(p)).on('end', () => {
      seen.push(Buffer.concat(parts).toString());
      response.end(JSON.stringify({ choices: [{ finish_reason: 'stop', message: { content: JSON.stringify({ examples: [{ input: { amount_cents: 777 }, reason: 'middle' }] }) } }] }));
    });
  });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  let asked = answer({});
  await run('aiAssist');
  assert.match(asked.at(-1).first, /AI is off/);
  const inputs = ['box', 'some-model', `http://127.0.0.1:${server.address().port}/v1/chat/completions`];
  answer({ showQuickPick: items => items.find(i => i.label === 'local'), showInputBox: () => inputs.shift(), showWarningMessage: 'Save' });
  await run('aiConfigure');
  const pick = items => items.find(i => ['suggest-examples', 'BR-004/AC-01', 'box'].includes(i.label)) ?? items;
  asked = answer({ showQuickPick: pick });
  await run('aiAssist'); // The confirmation is dismissed.
  assert.equal(seen.length, 0);
  asked = answer({ showQuickPick: pick, showWarningMessage: 'Send' });
  await run('aiAssist');
  assert.equal(seen.length, 1);
  assert.match(asked.find(a => a.name === 'showWarningMessage').rest[0].detail, /some-model[^]*127\.0\.0\.1[^]*text of one requirement/);
  assert.match(x.commands.documents.get('/ai-request.txt'), /amount_cents/);
  assert.equal(x.controller.state.draft.length, 1);
  assert.match(fs.readFileSync(file('alpha', '.reqverdict/requirements.json').fsPath, 'utf8'), /"AI-01"/);
  asked = answer({ showQuickPick: items => items.find(i => i.label === 'openai'), showInputBox: options => options.title.includes('name') ? 'oa' : 'm', showWarningMessage: 'Save' });
  await run('aiConfigure');
  const oa = items => items.find(i => i.label === 'oa') ?? items[0];
  answer({ showQuickPick: oa, showInputBox: options => { assert.equal(options.password, true); return 'sk-synthetic-key'; } });
  await run('aiSetKey');
  assert.equal(await x.context.secrets.get('ai:openai:oa'), 'sk-synthetic-key');
  answer({ showQuickPick: oa, showWarningMessage: 'Delete' });
  await run('aiDeleteKey');
  assert.equal(await x.context.secrets.get('ai:openai:oa'), undefined);
  asked = answer({ showQuickPick: oa, showWarningMessage: 'Send' });
  await run('aiTest');
  assert.match(asked.at(-1).first, /No key is stored/);
  server.close();
  note('optional AI: off by default, previewed, accepted by choice, keys in secret storage');
}

async function editing(x) {
  const c = x.controller;
  await x.opened;
  assert.equal(c.status, 'ready', c.problem); // A single project needs no question.
  answer({});
  await run('runAll');
  const launches = x.Core.launches;
  const uri = file('alpha', 'services/discount.py');
  const document = await vscode.workspace.openTextDocument(uri);
  const editor = await vscode.window.showTextDocument(document);
  const original = document.getText();
  const put = async body => { await editor.edit(e => e.replace(new vscode.Range(0, 0, document.lineCount, 0), body)); };

  await put(original.replace('15000', '10000'));
  assert.equal(c.unsaved().length, 1);
  assert.equal(c.state.evaluation.verdict, 'FAILED');
  let asked = answer({});
  assert.equal(Object.values(await run('runAll')).filter(v => v !== 'skipped').length, 0);
  assert.match(asked[0].first, /1 unsaved files are not part/);
  note('unsaved text is unverified');

  const start = Date.now();
  await document.save();
  await until(() => c.historical, 'the immediate historical mark', 2000);
  await until(() => !c.historical && c.state.evaluation.requirements[0].state === 'STALE', 'stale evidence', 5000);
  note(`stale ${Date.now() - start} ms after saving`);
  assert.equal(x.problems.collection.get(uri)?.length ?? 0, 0);
  assert.equal(Object.values(await run('runAll')).filter(v => v === 'passed').length, 10);
  assert.equal(c.state.evaluation.verdict, 'PASSED');

  await run('toggleRerun');
  await put(original);
  await document.save();
  await until(() => c.state.evaluation.verdict === 'FAILED' && !c.historical && !c.running, 'the automatic rerun');
  const slow = 'import time\n# @requirement BR-004\ndef calculate_discount(amount_cents):\n    time.sleep(60)\n';
  await put(slow);
  await document.save();
  await until(() => c.running, 'the slow run');
  await sleep(1500);
  await put(original.replace('15000', '10000'));
  await document.save(); // The slow run is now obsolete and must be cancelled, then replaced.
  const took = await until(() => c.state.evaluation.verdict === 'PASSED' && !c.historical && !c.running, 'the replacement run', 25000);
  // A change between the click and the confirmation of the core also cancels, and the echo of a save does not.
  await run('toggleRerun');
  await until(() => !c.busy, 'the last automatic run', 30000);
  await put(slow);
  await document.save();
  const call = c.core.call.bind(c.core);
  const event = c.core.onEvent;
  let copied = false; // Before that, the run would simply use the changed file.
  c.core.onEvent = (method, params) => { copied ||= method === 'run.progress' && params.phase !== 'snapshot'; event(method, params); };
  let late = true;
  c.core.call = async (method, params) => {
    const result = await call(method, params);
    if (method === 'run.start' && late) { late = false; await until(() => copied, 'the copy'); await put(original); await document.save(); await sleep(1500); } // Every file event arrives before the reply.
    return result;
  };
  const first = await Promise.race([c.run('local', []), sleep(20000)]);
  c.core.call = call;
  c.core.onEvent = event;
  assert.equal(first?.cancelled, true, `The outdated run was not cancelled. ${JSON.stringify(first)}`);
  await put(original.replace('15000', '10000'));
  await document.save();
  await sleep(150);
  const echo = await c.run('local', []);
  assert.equal(echo.result?.exit_code, 0, JSON.stringify(echo));
  await until(() => c.state.evaluation.verdict === 'PASSED' && !c.historical, 'the verdict after the echo');
  note(`automatic rerun is opt-in, and an obsolete run was replaced in ${took} ms`);

  await assistance(x);
  assert.equal(c.state.evaluation.verdict, 'INCOMPLETE'); // The accepted example needs the normal approvals.

  c.core.child.kill();
  await until(() => c.status === 'stopped', 'the stop');
  assert.ok(c.historical && c.state.evaluation.verdict === 'INCOMPLETE');
  assert.match(text(x.views.roots.readiness), /Verdict \| INCOMPLETE, historical/);
  asked = answer({});
  await run('verify');
  assert.equal(x.Core.launches, launches + 1); // Verify restarted the core on the user's request only.
  assert.equal(c.historical, false);
  await vscode.workspace.getConfiguration('reqverdict').update('corePath', path.join(uri.fsPath, 'missing'), vscode.ConfigurationTarget.Global);
  await until(() => c.status === 'stopped', 'the missing core');
  assert.match(c.problem, /not found/);
  assert.ok(c.historical);
  await vscode.workspace.getConfiguration('reqverdict').update('corePath', process.execPath, vscode.ConfigurationTarget.Global);
  await sleep(300);
  note('stopped, missing and restarted core');
}

async function restricted(x) {
  assert.equal(vscode.workspace.isTrusted, false);
  await x.opened;
  const asked = answer({ showQuickPick: items => items[0], showWarningMessage: 'Save' });
  const declared = vscode.extensions.all.find(e => e.id.endsWith('.reqverdict')).packageJSON.contributes.commands.map(d => d.command);
  const registered = await vscode.commands.getCommands(true);
  assert.deepEqual(declared.filter(d => !registered.includes(d)), []);
  for (const command of declared.filter(d => d !== 'reqverdict.openHelp')) { await vscode.commands.executeCommand(command, { target: { select: 'BR-004', symbol: 'a:b' } }); }
  const item = [...x.commands.testing.tests.items];
  assert.equal(item.length, 0);
  assert.deepEqual(await x.commands.testing.run(new vscode.TestRunRequest(), new vscode.CancellationTokenSource().token), {});
  await vscode.workspace.openTextDocument(file('alpha', 'services/discount.py'));
  await sleep(1000);
  assert.equal(x.Core.launches, 0);
  assert.equal(vscode.window.terminals.length, 0);
  assert.equal(x.controller.status, 'restricted');
  assert.ok(asked.every(a => /Restricted Mode/.test(a.first)));
  note(`${declared.length - 1} commands refused, no process started`);
}

exports.run = async () => {
  try {
    const extension = vscode.extensions.all.find(e => e.id.endsWith('.reqverdict'));
    const parts = await extension.activate();
    const c = parts.controller;
    report = () => JSON.stringify([c.status, c.problem, c.historical, c.running, c.busy, c.state?.evaluation.verdict, c.state?.evaluation.codes]);
    await { trusted, editing, restricted }[process.env.RV_SCENARIO](parts);
    note('done');
  } catch (error) {
    note(`${error.stack}\nState: ${report()}`);
    throw error;
  }
};
