/** Test Explorer nodes: project, requirement, criterion, then case or mapped test (VS-04). */
import * as path from 'node:path';
import * as vscode from 'vscode';
import { Controller, RunEnd } from './controller';
import { Position, outcomeText } from './types';

type Leaf = { status: string; code: string | null; run: string | null; duration_ms?: number | null; message: vscode.TestMessage };

export class Testing implements vscode.Disposable {
  readonly tests = vscode.tests.createTestController('reqverdict', 'ReqVerdict');
  private readonly leaves = new Map<string, Leaf>();
  private readonly select = new WeakMap<vscode.TestItem, string[]>();
  private shown: unknown;

  constructor(private readonly c: Controller, private readonly start: (select: string[]) => Promise<RunEnd | undefined>) {
    this.tests.createRunProfile('Run approved cases', vscode.TestRunProfileKind.Run, async (request, token) => { await this.run(request, token); }, true);
    c.onDidChange(() => this.update());
  }

  dispose(): void { this.tests.dispose(); }

  private update(): void {
    const { state, root } = this.c;
    const usable = this.c.status === 'ready' || this.c.status === 'starting' ? state : undefined;
    if (usable === this.shown) { return; }
    this.shown = usable;
    this.leaves.clear();
    if (!usable || !root) { this.tests.items.replace([]); return; }
    const at = (p?: Position): vscode.Uri | undefined => p && vscode.Uri.file(path.join(root.uri.fsPath, p.path));
    const make = (parent: vscode.TestItem | undefined, id: string, label: string, position?: Position, select: string[] = []): vscode.TestItem => {
      const item = this.tests.createTestItem(parent ? `${parent.id}\n${id}` : id, label, at(position));
      if (position) { item.range = new vscode.Range(position.line - 1, 0, position.line - 1, 0); }
      parent?.children.add(item);
      this.select.set(item, select);
      return item;
    };
    const project = make(undefined, root.uri.toString(), usable.evaluation.project);
    for (const r of usable.evaluation.requirements) {
      const requirement = make(project, r.id, r.id, undefined, [r.id]);
      requirement.description = r.text;
      for (const k of r.criteria) {
        if (!k.cases.length && !k.tests.length) { continue; } // Manual criteria stay in the sidebar.
        const criterion = make(requirement, k.id, k.id, undefined, [k.key]);
        for (const x of k.cases) {
          const position = usable.symbols[x.symbol];
          const item = make(criterion, x.id, x.id, position, [k.key]);
          item.description = `${x.rules.join(', ')} ${JSON.stringify(x.input)}`;
          const places = k.rules.filter(q => x.rules.includes(q.id)).flatMap(q => q.source ?? []).map(p => p.sheet ? `${p.sheet}!${p.cells ?? p.row}` : `line ${p.line}`);
          const message = x.status === 'fail' ? vscode.TestMessage.diff(`${k.key} ${x.rules.join(', ')} (${[r.source?.file, ...places].join(' ')})`, outcomeText(x.expected), outcomeText(x.observed))
            : new vscode.TestMessage(x.code ?? x.status);
          if (item.uri && item.range) { message.location = new vscode.Location(item.uri, item.range); }
          this.leaves.set(item.id, { ...x, message });
        }
        for (const t of k.tests) {
          const item = make(criterion, t.id, t.id, usable.tests[t.id.split('[')[0]], [k.key]);
          const message = new vscode.TestMessage(`${t.code ?? t.status}. Open the test for details.`);
          if (item.uri && item.range) { message.location = new vscode.Location(item.uri, item.range); }
          this.leaves.set(item.id, { ...t, message });
        }
      }
    }
    this.tests.items.replace([project]);
  }

  /** Publish the outcomes that belong to exactly this run. */
  publish(run: vscode.TestRun, end: RunEnd | undefined, wanted: ReadonlySet<string>): Record<string, string> {
    const published: Record<string, string> = {};
    const visit = (item: vscode.TestItem, inside: boolean): void => {
      const chosen = inside || wanted.size === 0 || wanted.has(item.id);
      item.children.forEach(child => visit(child, chosen));
      const leaf = this.leaves.get(item.id);
      if (!leaf || !chosen) { return; }
      const mine = end?.result && leaf.run === end.result.run;
      const time = leaf.duration_ms ?? undefined;
      const outcome = !mine ? 'skipped' : leaf.status === 'pass' ? 'passed' : leaf.status === 'fail' ? 'failed' : ['skip', 'skipped', 'xfail', 'xpass', 'missing', 'not_run', 'untested'].includes(leaf.status) ? 'skipped' : 'errored';
      published[item.id] = outcome;
      if (outcome === 'passed') { run.passed(item, time); } else if (outcome === 'failed') { run.failed(item, leaf.message, time); }
      else if (outcome === 'errored') { run.errored(item, leaf.message, time); } else { run.skipped(item); }
    };
    this.tests.items.forEach(item => visit(item, false));
    return published;
  }

  async run(request: vscode.TestRunRequest, token: vscode.CancellationToken): Promise<Record<string, string>> {
    const chosen = request.include ?? [];
    const select = [...new Set(chosen.flatMap(i => this.select.get(i) ?? []))];
    const wanted = new Set(chosen.map(i => i.id));
    const run = this.tests.createTestRun(request);
    const stop = token.onCancellationRequested(() => void this.c.cancel());
    try {
      const end = await this.start(chosen.some(i => !(this.select.get(i) ?? []).length) ? [] : select);
      if (end?.error) { run.appendOutput(`${end.error.code}: ${end.error.message} ${end.error.action}\r\n`.replace(/[\u0000-\u0009\u000b\u000c\u000e-\u001f]/g, ' ')); }
      return this.publish(run, end, wanted);
    } finally {
      stop.dispose();
      run.end();
    }
  }
}
