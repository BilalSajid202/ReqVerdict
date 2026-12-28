/** Diagnostics for failures, unresolved bindings and rule findings that have a real text location. */
import * as path from 'node:path';
import * as vscode from 'vscode';
import { Controller } from './controller';
import { outcomeText } from './types';

export class Problems implements vscode.Disposable {
  readonly collection = vscode.languages.createDiagnosticCollection('reqverdict');
  private readonly listener: vscode.Disposable;
  private shown: unknown;

  constructor(private readonly c: Controller) {
    this.listener = c.onDidChange(() => {
      const now = c.historical ? undefined : c.state;
      if (now !== this.shown) { this.shown = now; this.update(); }
    });
  }

  dispose(): void { this.listener.dispose(); this.collection.dispose(); }

  private update(): void {
    this.collection.clear();
    const { state, root } = this.c;
    if (!state || !root || this.c.historical) { return; } // A stale failure must not be drawn over changed code.
    const files = new Map<string, vscode.Diagnostic[]>();
    const add = (rel: string, line: number, message: string, severity: vscode.DiagnosticSeverity, code: string): void => {
      const item = new vscode.Diagnostic(new vscode.Range(line - 1, 0, line - 1, 500), message, severity);
      item.source = 'ReqVerdict';
      item.code = code;
      const file = path.join(root.uri.fsPath, rel);
      files.set(file, [...(files.get(file) ?? []), item]);
    };
    for (const r of state.evaluation.requirements) {
      for (const k of r.criteria) {
        for (const x of k.cases.filter(v => v.current && v.status !== 'pass').slice(0, 20)) {
          const at = state.symbols[x.symbol];
          if (at) {
            add(at.path, at.line, x.status === 'fail' ? `${k.key} ${x.rules.join(', ')}: ${JSON.stringify(x.input)} must give ${outcomeText(x.expected)}, but the code gave ${outcomeText(x.observed)}.`
              : `${k.key} ${x.id}: ${x.code ?? x.status}.`, x.status === 'fail' ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Warning, x.code ?? x.status);
          }
        }
      }
    }
    for (const p of state.problems) { if (p.path && p.line) { add(p.path, p.line, p.message, vscode.DiagnosticSeverity.Warning, p.code); } }
    for (const f of state.analysis.findings) {
      const file = state.draft.find(d => d.id === f.requirement)?.source?.file;
      const line = f.sources.find(s => s.line)?.line; // Workbook rows have no text line and stay in the Rule Conflicts view.
      if (file && line) { add(file, line, `${f.requirement}: ${f.message}`, f.severity === 'blocking' ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Information, f.code); }
    }
    this.collection.set([...files].map(([file, items]) => [vscode.Uri.file(file), items]));
  }
}
