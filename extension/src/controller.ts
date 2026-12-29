/** Holds the active project and its latest state. Every view renders from here. */
import * as path from 'node:path';
import * as vscode from 'vscode';
import { Core, CoreError, findCore } from './core';
import { State } from './types';

export type Status = 'restricted' | 'noProject' | 'choose' | 'starting' | 'stopped' | 'ready';
const MARKER = '.reqverdict/project.json';
const DEBOUNCE_MS = 400;
const IGNORED = /(^|\/)(\.git|\.hg|\.venv|venv|node_modules|__pycache__|\.pytest_cache|\.vscode)(\/|$)/;

export interface RunResult { run: string; exit_code: number; counts: Record<string, number>; full: boolean; isolated: boolean; trust: string }
export interface RunEnd { result?: RunResult; cancelled?: boolean; error?: { code: string; message: string; action: string } }

export class Controller implements vscode.Disposable {
  private readonly changed = new vscode.EventEmitter<void>();
  readonly onDidChange = this.changed.event;
  status: Status = 'restricted';
  state?: State;
  /** True when `state` was not confirmed by the running core. It is then history, never a verdict (VS-08). */
  historical = true;
  problem = '';
  root?: vscode.WorkspaceFolder;
  running?: { token: string; done: number; total: number; phase: string };
  readonly core: Core;
  private finish?: (end: RunEnd) => void;
  /** Receives the outcome of the one AI request in progress. */
  answered?: (params: any) => void;
  private idle: Promise<unknown> = Promise.resolve();
  private lastRun?: { profile: string; select: string[] };
  private timer?: NodeJS.Timeout;
  private refreshing?: Promise<void>;
  private again = false;
  private edits = 0;
  private readonly stamps = new Map<string, string>();
  private readonly disposables: vscode.Disposable[] = [this.changed];

  constructor(private readonly context: vscode.ExtensionContext) {
    this.core = new Core(context.globalStorageUri.fsPath, (method, params) => this.event(method, params), reason => {
      this.answered?.({ error: { code: 'CORE_STOPPED', message: reason, action: 'The request may still be charged. It is not repeated.' } });
      this.answered = undefined;
      this.finish?.({ error: { code: 'CORE_STOPPED', message: reason, action: 'Run "ReqVerdict: Restart Core".' } });
      this.historical = true;
      this.set('stopped', reason);
    });
    const watcher = vscode.workspace.createFileSystemWatcher('**/*');
    const noticed = async (u: vscode.Uri): Promise<void> => { if (await this.isNew(u)) { this.touched(u); } };
    this.disposables.push(watcher, watcher.onDidChange(noticed), watcher.onDidCreate(noticed), watcher.onDidDelete(u => this.touched(u)),
      vscode.workspace.onDidSaveTextDocument(d => { this.touched(d.uri); void this.isNew(d.uri); }),
      vscode.workspace.onDidChangeTextDocument(e => { if (this.owns(e.document.uri)) { this.changed.fire(); } }),
      vscode.workspace.onDidChangeWorkspaceFolders(() => void this.open()),
      vscode.workspace.onDidGrantWorkspaceTrust(() => void this.open()),
      vscode.workspace.onDidChangeConfiguration(e => { if (e.affectsConfiguration('reqverdict.corePath')) { void this.restart(); } }));
  }

  dispose(): void {
    clearTimeout(this.timer);
    this.disposables.forEach(d => d.dispose());
  }

  private set(status: Status, problem = ''): void {
    this.status = status;
    this.problem = problem;
    void vscode.commands.executeCommand('setContext', 'reqverdict.status', status);
    void vscode.commands.executeCommand('setContext', 'reqverdict.running', this.running !== undefined);
    this.changed.fire();
  }

  owns(uri: vscode.Uri): boolean {
    return uri.scheme === 'file' && this.root !== undefined && vscode.workspace.getWorkspaceFolder(uri)?.uri.toString() === this.root.uri.toString();
  }

  /** Evidence covers files on disk only, so unsaved text is reported as unverified. */
  unsaved(): vscode.TextDocument[] {
    return vscode.workspace.textDocuments.filter(d => d.isDirty && this.owns(d.uri));
  }

  async projects(): Promise<vscode.WorkspaceFolder[]> {
    const found = await Promise.all((vscode.workspace.workspaceFolders ?? []).filter(f => f.uri.scheme === 'file').map(async folder => {
      try { await vscode.workspace.fs.stat(vscode.Uri.joinPath(folder.uri, MARKER)); return [folder]; } catch { return []; }
    }));
    return found.flat();
  }

  private key(root: vscode.WorkspaceFolder): string { return `last:${root.uri.toString()}`; }

  /** Pick the active project, then connect. `choice` comes from the user. */
  async open(choice?: vscode.WorkspaceFolder): Promise<void> {
    const projects = await this.projects();
    const remembered = this.context.workspaceState.get<string>('active');
    const root = choice ?? projects.find(p => p.uri.toString() === remembered) ?? (projects.length === 1 ? projects[0] : undefined);
    if (root?.uri.toString() !== this.root?.uri.toString()) {
      this.state = root && this.context.workspaceState.get<State>(this.key(root));
      this.historical = true;
      this.root = root;
      await this.core.stop(); // One process for each project keeps folders apart.
    }
    if (choice) { await this.context.workspaceState.update('active', choice.uri.toString()); }
    if (!vscode.workspace.isTrusted) { this.set('restricted'); return; }
    if (!root) { this.set(projects.length ? 'choose' : 'noProject'); return; }
    if (!this.core.running) { await this.connect(root); } else { await this.refresh(); }
  }

  async restart(): Promise<void> {
    if (!vscode.workspace.isTrusted) { this.set('restricted'); return; }
    await this.core.stop();
    this.historical = true;
    await this.open();
  }

  program(): string | undefined {
    return findCore(vscode.workspace.getConfiguration('reqverdict').get<string>('corePath', ''), (vscode.workspace.workspaceFolders ?? []).map(f => f.uri.fsPath));
  }

  private async connect(root: vscode.WorkspaceFolder): Promise<void> {
    const program = this.program();
    if (!program) { this.set('stopped', 'The reqverdict program was not found.'); return; }
    this.set('starting');
    try {
      await this.core.start(program);
      await this.core.call('project.open', { root: root.uri.fsPath });
    } catch (error) {
      await this.core.stop();
      this.set('stopped', this.explain(error));
      return;
    }
    await this.refresh();
  }

  explain(error: unknown): string {
    return error instanceof CoreError ? `${error.message} ${error.action}`.trim() : error instanceof Error ? error.message : String(error);
  }

  /** One refresh at a time. A request during a refresh causes exactly one more. */
  refresh(): Promise<void> {
    if (this.refreshing) { this.again = true; return this.refreshing; }
    this.refreshing = (async () => {
      do {
        this.again = false;
        const root = this.root;
        const edits = this.edits;
        try {
          const state = await this.core.call<State>('project.state');
          if (root !== this.root || !root) { continue; } // The project was switched. A waiting refresh still has to happen.
          this.state = state;
          this.historical = edits !== this.edits; // A file changed while the core was comparing. Another refresh follows.
          await this.context.workspaceState.update(this.key(root), state);
          this.set('ready');
        } catch (error) {
          if (root !== this.root) { continue; }
          this.historical = true;
          this.set(this.core.running ? 'ready' : 'stopped', this.explain(error));
        }
      } while (this.again);
    })().finally(() => { this.refreshing = undefined; });
    return this.refreshing;
  }

  get rerunEnabled(): boolean { return this.context.workspaceState.get('rerun', false); }

  /** Kept in private storage, so a repository cannot opt the user in through its settings. */
  async toggleRerun(): Promise<boolean> {
    await this.context.workspaceState.update('rerun', !this.rerunEnabled);
    return this.rerunEnabled;
  }

  /** The file watcher reports a save again, up to a second later. That echo must not cancel a run that started in between. */
  private async isNew(uri: vscode.Uri): Promise<boolean> {
    if (!this.owns(uri)) { return false; }
    try {
      const { mtime, size } = await vscode.workspace.fs.stat(uri);
      const stamp = `${mtime} ${size}`;
      const known = this.stamps.get(uri.fsPath) === stamp;
      this.stamps.set(uri.fsPath, stamp);
      return !known;
    } catch { return true; }
  }

  private touched(uri: vscode.Uri): void {
    if (!this.owns(uri) || !this.root || this.status === 'restricted') { return; }
    const rel = path.relative(this.root.uri.fsPath, uri.fsPath).replaceAll('\\', '/');
    const outputs = this.state?.evaluation.policy.output_paths ?? ['reports'];
    if (IGNORED.test(rel) || outputs.some(o => rel === o || rel.startsWith(`${o}/`))) { return; }
    this.edits++;
    this.historical = true; // The recorded evidence is in doubt until the core has compared the content again.
    this.changed.fire();
    if (this.running) { void this.cancel(); }
    clearTimeout(this.timer);
    this.timer = setTimeout(async () => {
      if (!this.core.running) { return; }
      await this.refresh();
      await this.idle; // The obsolete run was cancelled above. Let it finish leaving.
      if (this.rerunEnabled && this.lastRun && !this.unsaved().length && !this.finish) {
        const failed = (error: unknown): void => { this.set(this.status, `The automatic run failed. ${this.explain(error)}`); };
        void this.run(this.lastRun.profile, this.lastRun.select).then(end => { if (end.error && !end.cancelled) { failed(new CoreError(end.error.message, end.error.code, end.error.action)); } }, failed);
      }
    }, DEBOUNCE_MS);
  }

  private event(method: string, params: any): void {
    if (method === 'run.progress' && this.running) {
      this.running = { token: params.token, phase: params.phase, done: params.done, total: params.total };
      this.changed.fire();
    } else if (method === 'run.finished') {
      this.finish?.(params);
    } else if (method === 'ai.finished') {
      this.answered?.(params);
      this.answered = undefined;
    }
  }

  get busy(): boolean { return this.finish !== undefined; }

  run(profile: string, select: string[]): Promise<RunEnd> {
    const work = this.execute(profile, select);
    if (this.finish) { this.idle = Promise.allSettled([this.idle, work]); }
    return work;
  }

  private async execute(profile: string, select: string[]): Promise<RunEnd> {
    if (this.finish) { throw new CoreError('A run is in progress.', 'RUN_IN_PROGRESS', 'Wait for it, or cancel it.'); }
    this.lastRun = { profile, select };
    const edits = this.edits;
    const ended = new Promise<RunEnd>(resolve => { this.finish = resolve; });
    try {
      const { token } = await this.core.call<{ token: string }>('run.start', { profile, ...(select.length ? { select } : {}) });
      this.running = { token, phase: 'starting', done: 0, total: 0 };
      this.set(this.status, this.problem);
      if (edits !== this.edits) { void this.cancel(); } // A file changed before the core had confirmed the start.
      return await ended;
    } finally {
      this.finish = undefined;
      this.running = undefined;
      if (this.core.running) { await this.refresh(); } else { this.set('stopped', this.problem); }
    }
  }

  async cancel(): Promise<void> {
    if (this.running && this.core.running) { await this.core.call('run.cancel', { token: this.running.token }); }
  }
}
