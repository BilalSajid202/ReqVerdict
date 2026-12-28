/** Command palette actions. Every write shows its destination first. Approvals open a terminal and nothing else (VS-03). */
import * as path from 'node:path';
import * as vscode from 'vscode';
import { Assistance } from './ai';
import { Controller, RunEnd } from './controller';
import { CoreError } from './core';
import { Navigation } from './navigation';
import { Testing } from './testing';
import { Finding, placeText } from './types';
import { Node, Target } from './views';

const PREVIEW = 'reqverdict-preview';
const EXTENSIONS: Record<string, string> = { xlsx: 'xlsx', csv: 'csv', json: 'json', markdown: 'md', html: 'html' };
interface Preview { token: string; staged: any; changes: Record<string, string[]> }

export class Commands implements vscode.Disposable, vscode.TextDocumentContentProvider {
  private readonly disposables: vscode.Disposable[] = [];
  private readonly documents = new Map<string, string>();
  private readonly changed = new vscode.EventEmitter<vscode.Uri>();
  readonly onDidChange = this.changed.event;
  readonly testing: Testing;
  private terminals = new Set<vscode.Terminal>();

  constructor(private readonly c: Controller, private readonly navigation: Navigation, private readonly extension: vscode.Uri, secrets: vscode.SecretStorage) {
    const ai = new Assistance(c, secrets, (name, text) => this.page(name, text));
    this.testing = new Testing(c, select => this.execute(select));
    this.disposables.push(this.changed, this.testing, vscode.workspace.registerTextDocumentContentProvider(PREVIEW, this),
      vscode.window.onDidCloseTerminal(t => { if (this.terminals.delete(t)) { this.closed(t); } }));
    const all: Record<string, (...args: any[]) => unknown> = {
      selectProject: () => this.selectProject(), init: () => this.init(), refresh: () => this.refresh(), restartCore: () => c.restart(),
      import: () => this.import(), reviewRules: () => this.reviewRules(), approveRules: () => this.terminal('Approve rules', ['approve', 'rules']),
      map: (n?: Node) => this.map(n?.target), previewCases: () => this.previewCases(), approveBaseline: () => this.terminal('Approve plan', ['approve', 'plan']),
      reviewProfile: () => this.reviewProfile(), runSelected: (n?: Node) => this.runSelected(n?.target), runAll: () => this.runTests([]), cancelRun: () => c.cancel(),
      toggleRerun: () => this.toggleRerun(), integrity: () => this.integrity(), verify: () => this.verify(false), releaseCheck: () => this.verify(true),
      export: (kind?: unknown) => this.export(typeof kind === 'string' ? kind : undefined),
      aiConfigure: () => ai.configure(), aiSetKey: () => ai.setKey(false), aiReplaceKey: () => ai.setKey(true), aiDeleteKey: () => ai.deleteKey(), aiTest: () => ai.test(),
      aiAssist: () => ai.assist(), aiCancel: () => ai.cancel(),
      openSource: (n?: Node) => this.withTarget(n, t => navigation.source(t)), openCode: (n?: Node) => this.withTarget(n, t => navigation.code(t)),
    };
    for (const [name, action] of Object.entries(all)) {
      this.disposables.push(vscode.commands.registerCommand(`reqverdict.${name}`, async (...args: unknown[]) => {
        if (!vscode.workspace.isTrusted) {
          void vscode.window.showWarningMessage('ReqVerdict starts no process in Restricted Mode. Trust this workspace first.');
          return undefined;
        }
        try { return await action(...args); } catch (error) { await this.report(error); return undefined; }
      }));
    }
    this.disposables.push(vscode.commands.registerCommand('reqverdict.openHelp', async () => {
      const files = await vscode.workspace.fs.readDirectory(this.extension); // Packaging changes the case of this file name.
      const name = files.find(([n]) => n.toLowerCase() === 'readme.md')?.[0] ?? 'README.md';
      await vscode.commands.executeCommand('markdown.showPreview', vscode.Uri.joinPath(this.extension, name));
    }));
  }

  dispose(): void { this.disposables.forEach(d => d.dispose()); }
  provideTextDocumentContent(uri: vscode.Uri): string { return this.documents.get(uri.path) ?? ''; }

  private async report(error: unknown): Promise<void> {
    const code = error instanceof CoreError ? error.code : '';
    const next: Record<string, [string, string]> = {
      KEY_MISSING: ['Set Key', 'reqverdict.aiSetKey'], AI_OFF: ['Configure', 'reqverdict.aiConfigure'], CORE_STOPPED: ['Restart Core', 'reqverdict.restartCore'], PROFILE_NOT_REVIEWED: ['Review Profile', 'reqverdict.reviewProfile'],
      RULES_NOT_APPROVED: ['Approve Rules', 'reqverdict.approveRules'], NO_BASELINE: ['Approve Plan', 'reqverdict.approveBaseline'],
    };
    const [label, command] = next[code] ?? [];
    const picked = await vscode.window.showErrorMessage(`ReqVerdict: ${this.c.explain(error)}`, ...(label ? [label] : []));
    if (picked && command) { await vscode.commands.executeCommand(command); }
  }

  /** Text goes to a read-only document that is never a project file. */
  private async page(name: string, text: string): Promise<void> {
    const uri = vscode.Uri.from({ scheme: PREVIEW, path: `/${name}` });
    this.documents.set(uri.path, text);
    this.changed.fire(uri);
    await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(uri), { preview: true });
  }

  private rootOf(): vscode.WorkspaceFolder {
    if (!this.c.root) { throw new CoreError('No project is active.', 'NO_PROJECT', 'Select or create a project first.'); }
    return this.c.root;
  }

  private withTarget(node: Node | undefined, action: (t: Target) => Promise<void>): Promise<void> {
    if (!node) { throw new CoreError('Nothing is selected.', 'NO_TARGET', 'Use this action on an item of a ReqVerdict view.'); }
    return action(node.target);
  }

  private async selectProject(): Promise<void> {
    const projects = await this.c.projects();
    const picked = await vscode.window.showQuickPick(projects.map(p => ({ label: p.name, description: p.uri.fsPath, project: p })), { title: 'Active ReqVerdict project' });
    if (picked) { await this.c.open(picked.project); }
  }

  /** The program runs directly as the terminal process, so no shell ever parses an argument. */
  private terminal(name: string, args: string[], folder = this.rootOf()): vscode.Terminal {
    const program = this.c.program();
    if (!program) { throw new CoreError('The reqverdict program was not found.', 'CORE_STOPPED', 'Install it, or set its path.'); }
    const terminal = vscode.window.createTerminal({ name: `ReqVerdict: ${name}`, shellPath: program, shellArgs: ['--project', folder.uri.fsPath, ...args], cwd: folder.uri, isTransient: true });
    this.terminals.add(terminal);
    terminal.show();
    return terminal;
  }

  private closed(terminal: vscode.Terminal): void {
    const code = terminal.exitStatus?.code;
    void vscode.window.showInformationMessage(`${terminal.name} ${code === 0 ? 'finished' : `ended without completing${code === undefined ? '' : ` (code ${code})`}`}.`);
    void (this.c.status === 'ready' ? this.c.refresh() : this.c.open());
  }

  private async init(): Promise<void> {
    const without = [];
    const projects = new Set((await this.c.projects()).map(p => p.uri.toString()));
    for (const f of vscode.workspace.workspaceFolders ?? []) { if (!projects.has(f.uri.toString())) { without.push(f); } }
    const picked = without.length > 1 ? (await vscode.window.showQuickPick(without.map(f => ({ label: f.name, folder: f })), { title: 'Create a project in' }))?.folder : without[0];
    if (!picked) { throw new CoreError('Every open folder already has a project.', 'EXISTS'); }
    this.terminal('Create project', ['init'], picked);
  }

  private async reviewProfile(): Promise<void> {
    const picked = await vscode.window.showQuickPick([
      { label: 'acceptance', description: 'isolated container, required for release evidence' }, { label: 'local', description: 'runs with your own user rights, for development' },
    ], { title: 'Execution profile to review' });
    if (picked) { this.terminal('Review profile', ['profile', 'review', picked.label]); }
  }

  private async refresh(): Promise<void> {
    if (!this.c.core.running) { await this.c.restart(); } else { await this.c.refresh(); }
    if (this.c.problem) { throw new CoreError(this.c.problem, this.c.core.running ? 'REFRESH' : 'CORE_STOPPED'); }
  }

  private async import(): Promise<void> {
    const root = this.rootOf();
    const files = await vscode.window.showOpenDialog({ canSelectMany: false, defaultUri: root.uri, openLabel: 'Preview Import', filters: { 'Requirements': ['xlsx', 'csv', 'md', 'markdown', 'json'] } });
    if (!files?.length) { return; }
    const request: { path: string; sheets?: string[]; columns?: Record<string, string>; remap?: boolean } = { path: files[0].fsPath };
    let preview: Preview | undefined;
    for (let attempt = 0; !preview && attempt < 5; attempt++) {
      try { preview = await this.c.core.call<Preview>('import.preview', { ...request }); } catch (error) {
        if (!(error instanceof CoreError)) { throw error; }
        const details = error.details as { sheets?: string[]; missing?: string[]; columns?: string[] };
        if (error.code === 'SHEET_REQUIRED' && details.sheets) {
          const picked = await vscode.window.showQuickPick(details.sheets, { canPickMany: true, title: 'Worksheets to import' });
          if (!picked?.length) { return; }
          request.sheets = picked;
        } else if (error.code === 'HEADER_UNMAPPED' && details.missing && details.columns) {
          request.columns = { ...request.columns };
          for (const field of details.missing) {
            const picked = await vscode.window.showQuickPick(details.columns, { title: `Which column holds "${field}"?` });
            if (!picked) { return; }
            request.columns[field] = picked;
          }
        } else if (error.code === 'HEADER_CHANGED') {
          if (await vscode.window.showWarningMessage(error.message, { modal: true, detail: 'Continue only if you checked that the columns still mean the same.' }, 'Use New Columns') !== 'Use New Columns') { return; }
          request.remap = true;
        } else { throw error; }
      }
    }
    if (!preview) { throw new CoreError('The import could not be prepared.', 'IMPORT', 'Use "reqverdict import" in a terminal.'); }
    const { staged, changes } = preview;
    const lines = [`Import preview: ${files[0].fsPath}`, '', `${staged.accepted} rows accepted, ${staged.rejected_count} rejected, ${staged.ignored_count} ignored, ${staged.unresolved_count} passages left unapproved.`, '',
      ...['added', 'revised', 'deleted', 'moved'].filter(k => changes[k]?.length).map(k => `${k}: ${changes[k].join(', ')}`), ''];
    for (const [title, items, key] of [['Rejected', staged.rejected, 'message'], ['Warning', staged.warnings, 'message'], ['Ignored', staged.ignored, 'reason'], ['Unapproved text', staged.unresolved, 'text']]) {
      for (const item of items) { lines.push(`${title} ${placeText(item.where ?? {})}: ${String(item[key]).replace(/\s+/g, ' ')}`); }
    }
    await this.page('import-preview.txt', lines.join('\n'));
    const answer = await vscode.window.showWarningMessage('Save this import to the draft?', {
      modal: true, detail: `Destination: ${path.join(root.uri.fsPath, '.reqverdict')}\n${staged.rejected_count ? `${staged.rejected_count} rejected rows will NOT be imported.\n` : ''}The source file is not changed. Nothing is approved.`,
    }, staged.rejected_count ? 'Save Accepted Rows' : 'Save');
    if (!answer) { return; }
    await this.c.core.call('import.apply', { token: preview.token, allow_rejected: staged.rejected_count > 0 });
    await this.c.refresh();
  }

  private async reviewRules(): Promise<void> {
    await this.c.refresh();
    await vscode.commands.executeCommand('reqverdict.conflicts.focus');
    const found = this.c.state?.analysis;
    if (!found) { return; }
    const text = `${found.blocking} blocking findings and ${found.suggestions} suggestions.`;
    if (await vscode.window.showInformationMessage(text, ...(found.blocking ? [] : ['Approve Rules'])) === 'Approve Rules') { await vscode.commands.executeCommand('reqverdict.approveRules'); }
  }

  private async map(target?: Target): Promise<void> {
    const keys = [...new Set((this.c.state?.draft ?? []).flatMap(d => d.criteria))];
    const key = target?.criterion ?? await vscode.window.showQuickPick(keys, { title: 'Criterion to map' });
    if (!key) { return; }
    const suggested = await this.c.core.call<{ criterion: string; candidates: { symbol: string; path: string; line: number; reason: string }[] }[]>('mapping.suggest');
    const options = (suggested.find(s => s.criterion === key)?.candidates ?? []).map(x => ({ label: x.symbol, description: `${x.path}:${x.line}`, detail: `Suggestion only: ${x.reason}` }));
    const other = { label: 'Enter another symbol', description: '', detail: 'package.module:function' };
    const picked = await vscode.window.showQuickPick([...options, other], { title: `Function that implements ${key}` });
    const symbol = picked === other ? await vscode.window.showInputBox({ title: `Function that implements ${key}`, prompt: 'package.module:function' }) : picked?.label;
    if (!symbol) { return; }
    const destination = path.join(this.rootOf().uri.fsPath, '.reqverdict', 'bindings.json');
    if (await vscode.window.showWarningMessage(`Map ${key} to ${symbol}?`, { modal: true, detail: `Destination: ${destination}\nIt takes effect after plan approval.` }, 'Save') !== 'Save') { return; }
    await this.c.core.call('mapping.set', { criterion: key, symbol });
    await this.c.refresh();
  }

  private async previewCases(): Promise<void> {
    const made = await this.c.core.call<{ total: number; cases: { criterion: string; id: string; input: unknown; expected: any; rules: string[]; reasons: string[] }[] }>('cases.preview', { limit: 1000 });
    const lines = made.cases.map(x => `${x.criterion}  ${x.id}  ${JSON.stringify(x.input)}  expected ${JSON.stringify(x.expected.value)}  (${x.rules.join(', ')}: ${x.reasons.join(', ')})`);
    await this.page('cases.txt', [`${made.total} cases from the draft rules. Nothing was run and no file was written.`, '', ...lines, ...(made.total > lines.length ? [`${made.total - lines.length} more cases are not shown.`] : [])].join('\n'));
  }

  private async profile(): Promise<string | undefined> {
    const names = Object.entries(this.c.state?.profiles ?? {});
    if (!names.length) { throw new CoreError('No execution profile has been reviewed.', 'PROFILE_NOT_REVIEWED', 'Review one before running code.'); }
    if (names.length === 1) { return names[0][0]; }
    return (await vscode.window.showQuickPick(names.map(([label, p]) => ({ label, description: p.runner === 'container' ? 'isolated container' : 'local, not isolated' })), { title: 'Execution profile' }))?.label;
  }

  /** The only path that starts candidate code. */
  private async execute(select: string[]): Promise<RunEnd | undefined> {
    if (!vscode.workspace.isTrusted) { return undefined; }
    this.rootOf();
    const profile = await this.profile();
    if (!profile) { return undefined; }
    const unsaved = this.c.unsaved();
    if (unsaved.length) {
      const answer = await vscode.window.showWarningMessage(`${unsaved.length} unsaved files are not part of the evidence.`, { modal: true, detail: unsaved.map(d => vscode.workspace.asRelativePath(d.uri)).join('\n') }, 'Save and Run', 'Run Saved Content');
      if (!answer) { return undefined; }
      if (answer === 'Save and Run') { for (const d of unsaved) { await d.save(); } }
    }
    const end = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: 'ReqVerdict run', cancellable: true }, async (progress, token) => {
      token.onCancellationRequested(() => void this.c.cancel());
      const listener = this.c.onDidChange(() => { const r = this.c.running; if (r) { progress.report({ message: `${r.phase}: ${r.done} of ${r.total}` }); } });
      try { return await this.c.run(profile, select); } finally { listener.dispose(); }
    });
    if (end.error && !end.cancelled) { await this.report(new CoreError(end.error.message, end.error.code, end.error.action)); }
    return end;
  }

  private items(select: string[]): vscode.TestItem[] {
    const found: vscode.TestItem[] = [];
    this.testing.tests.items.forEach(project => project.children.forEach(r => {
      if (select.includes(r.label)) { found.push(r); }
      r.children.forEach(k => { if (select.includes(`${r.label}/${k.label}`)) { found.push(k); } });
    }));
    return found;
  }

  private async runTests(select: string[]): Promise<unknown> {
    const include = this.items(select);
    if (select.length && !include.length) { return this.execute(select); } // For example a requirement that has only manual criteria.
    const source = new vscode.CancellationTokenSource();
    try { return await this.testing.run(new vscode.TestRunRequest(select.length ? include : undefined), source.token); } finally { source.dispose(); }
  }

  private async runSelected(target?: Target): Promise<unknown> {
    let select = target?.select ? [target.select] : [];
    if (!select.length) {
      const picked = await vscode.window.showQuickPick((this.c.state?.evaluation.requirements ?? []).map(r => ({ label: r.id, description: `${r.state}, ${r.text}` })), { canPickMany: true, title: 'Requirements to run' });
      select = (picked ?? []).map(p => p.label);
    }
    return select.length ? this.runTests(select) : undefined;
  }

  private async toggleRerun(): Promise<void> {
    const on = await this.c.toggleRerun();
    void vscode.window.showInformationMessage(on ? 'Automatic rerun is on for this workspace. Saving a file repeats the last run and executes project code.' : 'Automatic rerun is off for this workspace.');
  }

  private async integrity(): Promise<void> {
    await this.c.refresh();
    const findings: Finding[] = this.c.state?.evaluation.findings ?? [];
    if (!findings.length) { void vscode.window.showInformationMessage('No open test integrity findings.'); return; }
    const picked = await vscode.window.showQuickPick(findings.map(f => ({ label: `${f.code} ${f.id}`, description: f.path, detail: `old line ${f.old_line ?? 'none'}, new line ${f.new_line ?? 'none'}: ${f.message}`, f })), { title: 'Test integrity findings' });
    if (!picked) { return; }
    const next = await vscode.window.showInformationMessage(`${picked.label}: ${picked.f.message}`, 'Open File', 'Review in Terminal');
    if (next === 'Open File') { await this.navigation.code({ path: picked.f.path, line: picked.f.new_line ?? undefined }); }
    if (next === 'Review in Terminal') { this.terminal('Review finding', ['approve', 'finding', picked.f.id]); }
  }

  private async verify(release: boolean): Promise<string> {
    await this.refresh();
    const e = this.c.state!.evaluation;
    await vscode.commands.executeCommand('reqverdict.readiness.focus');
    const text = `${release ? 'Release check' : 'Evidence'}: ${e.verdict}. ${e.verified} verified, ${e.failed} failed, ${e.unresolved} unresolved of ${e.applicable}.${this.c.unsaved().length ? ' Unsaved files are not covered.' : ''}`;
    void (e.verdict === 'PASSED' ? vscode.window.showInformationMessage(text) : vscode.window.showWarningMessage(text));
    return e.verdict;
  }

  private async export(kind?: string): Promise<void> {
    const root = this.rootOf();
    kind ??= await vscode.window.showQuickPick(Object.keys(EXTENSIONS), { title: 'Report format' });
    if (!kind) { return; }
    const folder = this.c.state?.evaluation.policy.output_paths[0] ?? 'reports';
    const rel = await vscode.window.showInputBox({ title: 'Report path in the project', value: `${folder}/rtm.${EXTENSIONS[kind]}`, prompt: `Approved folders: ${(this.c.state?.evaluation.policy.output_paths ?? [folder]).join(', ')}` });
    if (!rel) { return; }
    const full = path.resolve(root.uri.fsPath, rel);
    if (await vscode.window.showWarningMessage('Write this report?', { modal: true, detail: `Destination: ${full}\nExample values are masked unless the approved policy shares them.` }, 'Write') !== 'Write') { return; }
    try { await this.c.core.call('report.export', { format: kind, path: full }); } catch (error) {
      if (!(error instanceof CoreError) || error.code !== 'FILE_EXISTS') { throw error; }
      if (await vscode.window.showWarningMessage('Replace the existing report?', { modal: true, detail: full }, 'Replace') !== 'Replace') { return; }
      await this.c.core.call('report.export', { format: kind, path: full, replace: true });
    }
    if (await vscode.window.showInformationMessage(`Wrote ${full}`, 'Show in Folder') === 'Show in Folder') { await vscode.commands.executeCommand('revealFileInOS', vscode.Uri.file(full)); }
  }
}
