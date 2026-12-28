/** Moves between requirement, source row, symbol and test. A location is never invented (VS-05). */
import * as path from 'node:path';
import * as vscode from 'vscode';
import { Controller } from './controller';
import { Place, Position, placeText } from './types';
import { Target } from './views';

interface Rows { file: string; sheet: string; row: number; current: boolean; rows: { row: number; cells: string[] }[] }

export function escapeHtml(value: string): string {
  return value.replace(/[\u0000-\u0008\u000b-\u001f\u200b-\u200f\u202a-\u202e\u2060-\u2069]/g, '\ufffd')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/** Static HTML with no script, no remote content and no form (VS-07). */
export function rowsHtml(data: Rows, cells: string): string {
  const name = `${data.file}, ${data.sheet}!${cells}`;
  const body = data.rows.map(r => {
    const cited = r.row === data.row;
    return `<tr${cited ? ' class="cited" aria-current="true"' : ''}><th scope="row">${r.row}${cited ? ' (cited row)' : ''}</th>${r.cells.map(v => `<td>${escapeHtml(v)}</td>`).join('')}</tr>`;
  }).join('');
  return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>${escapeHtml(name)}</title><style>body{color:var(--vscode-foreground);font:var(--vscode-font-size) var(--vscode-font-family)}div{overflow-x:auto}table{border-collapse:collapse}
caption{text-align:left;padding:8px 0}th,td{border:1px solid var(--vscode-panel-border,currentColor);padding:4px 8px;text-align:left;vertical-align:top}
.cited th,.cited td{font-weight:600;border-width:2px;border-color:currentColor}div:focus-visible{outline:1px solid var(--vscode-focusBorder)}</style></head>
<body><h1>${escapeHtml(name)}</h1><p>Read-only preview.${data.current ? '' : ' The workbook changed after its last import, so this row may differ from the approved one.'}</p>
<div tabindex="0" role="region" aria-label="Worksheet rows"><table><caption>Rows around the cited row</caption><tbody>${body}</tbody></table></div></body></html>`;
}

export class Navigation implements vscode.Disposable {
  private panel?: vscode.WebviewPanel;
  html = '';

  constructor(private readonly c: Controller) {}

  dispose(): void { this.panel?.dispose(); }

  private file(rel: string): vscode.Uri | undefined {
    const root = this.c.root?.uri.fsPath;
    if (!root) { return undefined; }
    const full = path.resolve(root, rel);
    const back = path.relative(root, full);
    return back.startsWith('..') || path.isAbsolute(back) ? undefined : vscode.Uri.file(full);
  }

  private async show(rel: string, line?: number): Promise<void> {
    const uri = this.file(rel);
    if (!uri) { void vscode.window.showWarningMessage(`${rel} is outside the project.`); return; }
    const at = line ? new vscode.Range(line - 1, 0, line - 1, 0) : undefined;
    await vscode.window.showTextDocument(uri, { selection: at, preview: true });
  }

  async source(target: Target): Promise<void> {
    const source = target.source;
    if (!source) { void vscode.window.showInformationMessage('This item has no recorded source.'); return; }
    let place = source.places[0];
    if (source.places.length > 1) {
      const picked = await vscode.window.showQuickPick(source.places.map(p => ({ label: placeText(p), place: p })), { title: `${source.title}: choose a source location` });
      if (!picked) { return; }
      place = picked.place;
    }
    if (place?.sheet && place.row) { await this.sheet(source.file, place); return; }
    if (place?.line) { await this.show(source.file, place.line); return; }
    void vscode.window.showInformationMessage(`${source.title}. The source is ${source.file}${place ? `, ${placeText(place)}` : ''}. No exact line was recorded.`);
  }

  private async sheet(file: string, place: Place): Promise<void> {
    const data = await this.c.core.call<Rows>('source.preview', { file, sheet: place.sheet, row: place.row });
    if (!this.panel) {
      this.panel = vscode.window.createWebviewPanel('reqverdict.rows', 'Source rows', vscode.ViewColumn.Beside, { enableScripts: false, enableForms: false, localResourceRoots: [] });
      this.panel.onDidDispose(() => { this.panel = undefined; });
    }
    this.panel.title = `${path.basename(file)} ${placeText(place)}`;
    this.html = this.panel.webview.html = rowsHtml(data, place.cells ?? String(place.row));
    this.panel.reveal(undefined, false);
  }

  position(target: Target): Position | undefined {
    const state = this.c.state;
    if (target.path) { return { path: target.path, line: target.line ?? 1 }; }
    if (target.symbol) { return state?.symbols[target.symbol]; }
    return target.test ? state?.tests[target.test.split('[')[0]] : undefined;
  }

  async code(target: Target): Promise<void> {
    const found = this.position(target);
    if (!found) { void vscode.window.showWarningMessage(`${target.symbol ?? target.test ?? 'The code'} was not found in the current files.`); return; }
    await this.show(found.path, found.line);
  }
}
