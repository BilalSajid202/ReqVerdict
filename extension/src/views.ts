/** Five native tree views. Every status is written out as text (VS-01, VS-07). */
import * as path from 'node:path';
import * as vscode from 'vscode';
import { Controller } from './controller';
import { Criterion, Place, Reason, Requirement } from './types';

export interface Target { select?: string; source?: { file: string; places: Place[]; title: string }; symbol?: string; test?: string; criterion?: string; path?: string; line?: number }

export class Node extends vscode.TreeItem {
  children: Node[] = [];
  target: Target = {};

  constructor(label: string, description = '', icon?: string, children: Node[] = []) {
    super(label, children.length ? vscode.TreeItemCollapsibleState.Collapsed : vscode.TreeItemCollapsibleState.None);
    this.children = children;
    this.description = description;
    this.tooltip = description ? `${label}: ${description}` : label;
    this.accessibilityInformation = { label: this.tooltip };
    if (icon) { this.iconPath = new vscode.ThemeIcon(icon); }
  }

  with(target: Target): this {
    this.target = target;
    const uses = [target.select && 'run', target.source && 'source', (target.symbol || target.test || target.path) && 'code', target.criterion && 'map'].filter(Boolean);
    this.contextValue = uses.join(' ');
    return this;
  }

  /** A click or Enter passes only these arguments, so the target set by `with` goes along unless others are given. */
  runs(command: string, ...args: unknown[]): this {
    this.command = { command, title: String(this.label), arguments: args.length ? args : [{ target: this.target }] };
    return this;
  }
}

const ICONS: Record<string, string> = {
  VERIFIED: 'pass', FAILED: 'error', REVIEW: 'question', UNMAPPED: 'debug-disconnect', STALE: 'history', UNTESTED: 'circle-outline', PARTIAL: 'circle-slash', EXCLUDED: 'dash',
  pass: 'pass', fail: 'error',
};

function reasonNodes(reasons: Reason[]): Node[] {
  const groups = new Map<string, Reason[]>();
  for (const r of reasons) { groups.set(`${r.code} ${r.criterion ?? ''}`, [...(groups.get(`${r.code} ${r.criterion ?? ''}`) ?? []), r]); }
  return [...groups.values()].map(g => new Node(g[0].code, `${g.length > 1 ? `${g.length} items. ` : ''}${g[0].message} ${g[0].action}`, 'info'));
}

function sourceOf(r: Requirement, c?: Criterion): Target['source'] {
  if (!r.source) { return undefined; }
  const own = c?.rules.flatMap(x => x.source ?? []) ?? [];
  return { file: r.source.file, places: own.length ? own : r.source.locations ?? [], title: c ? `${c.key} ${c.text}` : `${r.id} ${r.text}` };
}

export function build(c: Controller): Record<string, Node[]> {
  const empty = { requirements: [], conflicts: [], evidence: [], readiness: [], reports: [] };
  const state = c.state;
  if (!state || c.status === 'choose' || c.status === 'noProject') { return empty; }
  const e = state.evaluation;
  const word = (s: string): string => c.historical ? `${s}, historical` : s;
  const live = !c.historical && c.status === 'ready';
  const shown = new Set(e.requirements.map(r => r.id));

  const requirements = e.requirements.map(r => {
    const criteria = r.criteria.map(k => {
      const rules = k.rules.map(x => new Node(x.id, `${x.condition} gives ${x.expected}`, 'symbol-boolean')
        .with({ source: r.source ? { file: r.source.file, places: x.source ?? [], title: `${k.key} ${x.id}` } : undefined }).runs('reqverdict.openSource'));
      const symbols = [...new Set(k.cases.map(x => x.symbol))].map(s => new Node(s, 'code', 'symbol-function').with({ symbol: s }).runs('reqverdict.openCode'));
      const tests = k.tests.map(t => new Node(t.id, `${t.status}${t.current ? '' : ', not current'}`, 'beaker').with({ test: t.id }).runs('reqverdict.openCode'));
      const manual = k.manual ? [new Node('Manual check', `${k.manual.outcome} by ${k.manual.reviewer}${k.manual.current ? '' : ', not current'}`, 'person')] : [];
      return new Node(k.id, `${word(k.state)}, ${k.kind}${k.text ? `, ${k.text}` : ''}`, ICONS[k.state], [...rules, ...symbols, ...tests, ...manual])
        .with({ select: k.key, source: sourceOf(r, k), symbol: k.cases[0]?.symbol, criterion: k.kind === 'table' ? k.key : undefined });
    });
    return new Node(r.id, `${word(r.state)}, ${r.priority ?? 'no priority'}, ${r.text}`, ICONS[r.state], [...reasonNodes(r.reasons), ...criteria])
      .with({ select: r.id, source: sourceOf(r) });
  });
  requirements.push(...state.draft.filter(d => !shown.has(d.id)).map(d => new Node(d.id, `draft, not in a baseline, ${d.text}`, 'edit',
    d.criteria.map(k => new Node(k, 'draft', 'edit').with({ criterion: k }))).with({ source: d.source ? { file: d.source.file, places: d.source.locations ?? [], title: d.id } : undefined })));
  requirements.push(...e.excluded.map(x => new Node(x.requirement, `EXCLUDED, ${x.reason}, approved by ${x.reviewer}`, ICONS.EXCLUDED)));

  const conflicts = state.analysis.findings.map(f => {
    const draft = state.draft.find(d => d.id === f.requirement);
    return new Node(`${f.code} ${f.criterion ? `${f.requirement}/${f.criterion}` : f.requirement}`, `${f.severity}, ${f.message}`, f.severity === 'blocking' ? 'error' : 'lightbulb')
      .with({ source: draft?.source ? { file: draft.source.file, places: f.sources, title: f.message } : undefined }).runs('reqverdict.openSource');
  });
  conflicts.push(...state.problems.map(p => new Node(p.code, p.message, 'warning')));
  if (!conflicts.length) { conflicts.push(new Node('No findings', 'the draft rules are complete and consistent', 'pass')); }

  const evidence = e.requirements.flatMap(r => r.criteria.map(k => {
    const order = [...k.cases].sort((a, b) => Number(a.status === 'pass') - Number(b.status === 'pass')); // What needs attention comes first.
    const cases = order.map(x => new Node(Object.entries(x.input).map(([n, v]) => `${n} ${String(v)}`).join(', '), `${x.status}${x.current ? '' : x.run ? ', historical' : ''}, ${x.rules.join(', ')}, ${x.id}`,
      x.current && !c.historical ? ICONS[x.status] ?? 'warning' : 'history')
      .with({ symbol: x.symbol, source: r.source ? { file: r.source.file, places: k.rules.filter(q => x.rules.includes(q.id)).flatMap(q => q.source ?? []), title: `${k.key} ${x.id}` } : undefined })
      .runs('reqverdict.openCode'));
    const hidden = (k.cases_total ?? cases.length) - cases.length;
    if (hidden > 0) { cases.push(new Node(`${hidden} more cases`, 'use the command line or an export to see them', 'ellipsis')); }
    const tests = k.tests.map(t => new Node(t.id, `${t.status}${t.current ? '' : t.run ? ', historical' : ''}`, t.current ? ICONS[t.status] ?? 'warning' : 'history').with({ test: t.id }).runs('reqverdict.openCode'));
    return new Node(k.key, word(k.state), ICONS[k.state], [...cases, ...tests]).with({ select: k.key, source: sourceOf(r, k), symbol: k.cases[0]?.symbol });
  }));
  evidence.unshift(...e.findings.map(f => new Node(`${f.code} ${f.id}`, `${f.path}, ${f.message}`, 'warning').with({ path: f.path, line: f.new_line ?? undefined }).runs('reqverdict.openCode')));

  const run = e.identity.runs.at(-1);
  const readiness = [
    new Node('Verdict', live ? e.verdict : `${e.verdict}, historical`, live ? (e.verdict === 'PASSED' ? 'pass' : e.verdict === 'FAILED' ? 'error' : 'warning') : 'history'),
    new Node('Counts', `${e.verified} verified, ${e.failed} failed, ${e.unresolved} unresolved of ${e.applicable} applicable`, 'list-ordered'),
    new Node('Project', e.project, 'folder'),
    new Node('Baseline', e.baseline ?? 'none', 'milestone'),
    new Node('Snapshot', e.identity.content?.slice(0, 16) ?? 'none until the first baseline', 'device-camera'),
    new Node('Latest run', run ? `${run.id}, ${run.stale.length ? 'stale, ' : ''}${run.full ? 'full' : 'partial'} scope, trust ${run.trust}, ${run.isolated ? 'isolated' : 'not isolated'}` : 'none', 'history'),
    new Node('Network mode', state.network === 'off' ? 'offline, no provider is configured' : state.network, 'globe'),
    ...e.blockers.map(b => new Node(b.code, `${b.message} ${b.action}`, 'error')),
  ];

  const reports = [['xlsx', 'Excel workbook'], ['csv', 'CSV'], ['json', 'JSON'], ['markdown', 'Markdown'], ['html', 'HTML']]
    .map(([kind, name]) => new Node(`Export ${name}`, `in the folder ${e.policy.output_paths.join(', ')}`, 'export').runs('reqverdict.export', kind));
  return { requirements, conflicts, evidence, readiness, reports };
}

/** One sentence that says how far the shown state can be trusted. */
export function notice(c: Controller): string {
  if (c.status === 'restricted') { return c.state ? 'Restricted Mode. This is the last stored result. It is historical only.' : ''; }
  if (c.status === 'stopped') { return `${c.problem}${c.state ? ' The last result below is historical only.' : ''}`; }
  if (c.status === 'starting') { return `Starting ReqVerdict and reading the project.${c.state ? ' The result below is historical until then.' : ''}`; }
  if (c.running) { return `Running. ${c.running.phase}: ${c.running.done} of ${c.running.total}.`; }
  const unsaved = c.unsaved().length;
  if (unsaved) { return `UNVERIFIED: ${unsaved} unsaved ${unsaved === 1 ? 'file is' : 'files are'} not covered by this evidence.`; }
  if (c.problem) { return c.problem; }
  return c.historical && c.state ? 'Checking the changed files. The result below is historical until then.' : '';
}

export class Views implements vscode.Disposable {
  private readonly disposables: vscode.Disposable[] = [];
  roots: Record<string, Node[]> = {};

  constructor(private readonly controller: Controller) {
    const parts = ['requirements', 'conflicts', 'evidence', 'readiness', 'reports'].map(name => {
      const changed = new vscode.EventEmitter<void>();
      const view = vscode.window.createTreeView<Node>(`reqverdict.${name}`, {
        treeDataProvider: { onDidChangeTreeData: changed.event, getTreeItem: n => n, getChildren: n => n ? n.children : this.roots[name] ?? [] }, showCollapseAll: name !== 'reports',
      });
      this.disposables.push(changed, view);
      return { changed, view };
    });
    const bar = vscode.window.createStatusBarItem('reqverdict.status', vscode.StatusBarAlignment.Left);
    bar.name = 'ReqVerdict';
    bar.command = 'reqverdict.requirements.focus';
    let signature: unknown;
    const update = (): void => {
      const c = this.controller;
      const now = [c.state, c.historical, c.status, c.problem].map(String).join();
      const text = notice(c);
      parts.forEach(p => { p.view.message = text || undefined; p.view.description = c.root ? path.basename(c.root.uri.fsPath) : ''; });
      if (c.root) {
        const verdict = c.state ? `${c.state.evaluation.verdict}${c.historical ? ' (historical)' : ''}` : 'no result';
        bar.text = `ReqVerdict: ${c.running ? 'running' : c.status === 'starting' ? 'starting' : c.unsaved().length ? 'unverified' : verdict}`;
        bar.tooltip = text || `${c.root.name}, baseline ${c.state?.evaluation.baseline ?? 'none'}`;
        bar.accessibilityInformation = { label: `${bar.text}. ${bar.tooltip}` };
        bar.show();
      } else { bar.hide(); }
      if (c.state === signature && this.last === now) { return; } // Typing must not rebuild the trees.
      signature = c.state;
      this.last = now;
      this.roots = build(c);
      parts.forEach(p => p.changed.fire());
    };
    this.disposables.push(bar, controller.onDidChange(update));
    update();
  }

  private last = '';
  dispose(): void { this.disposables.forEach(d => d.dispose()); }
}
