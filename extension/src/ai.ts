/** Optional AI assistance. Off by default. Each request is shown in full and confirmed. Keys live only in SecretStorage (section 9). */
import * as vscode from 'vscode';
import { Controller } from './controller';
import { CoreError } from './core';

interface Status { network: string; profiles: Record<string, { provider: string; model: string }>; actions: Record<string, string> }
interface Preview {
  token: string; provider: string; model: string; destination: string; headers: Record<string, string>; data_categories: string[]; payload: string;
  input_bytes: number; input_tokens_estimate: number; max_output_tokens: number; note: string;
}
interface Finished { result?: any; choices?: { change: string; problem: string | null }[]; error?: { code: string; message: string; action: string } }

export class Assistance {
  constructor(private readonly c: Controller, private readonly secrets: vscode.SecretStorage, private readonly page: (name: string, text: string) => Promise<void>) {}

  private status(): Promise<Status> { return this.c.core.call<Status>('ai.status'); }
  private secret(provider: string, name: string): string { return `ai:${provider}:${name}`; }

  private async profile(hosted = false): Promise<{ name: string; provider: string; model: string } | undefined> {
    const all = Object.entries((await this.status()).profiles).filter(([, p]) => !hosted || p.provider !== 'local');
    if (!all.length) { throw new CoreError(hosted ? 'There is no AI profile that uses a key.' : 'AI is off. No profile is configured.', 'AI_OFF', 'Configure one only if you want assistance.'); }
    const picked = await vscode.window.showQuickPick(all.map(([label, p]) => ({ label, description: `${p.provider}, ${p.model}` })), { title: 'AI profile' });
    const found = picked && all.find(([n]) => n === picked.label);
    return found && { name: found[0], ...found[1] };
  }

  async configure(): Promise<void> {
    const provider = await vscode.window.showQuickPick([
      { label: 'anthropic', description: 'api.anthropic.com, with your own key' }, { label: 'openai', description: 'api.openai.com, with your own key' },
      { label: 'local', description: 'a model server on this computer' },
    ], { title: 'AI provider' });
    if (!provider) { return; }
    const name = await vscode.window.showInputBox({ title: 'Profile name', prompt: 'Letters, digits, "-" and "_"' });
    const model = name && await vscode.window.showInputBox({ title: 'Model', prompt: `Exact model identifier at ${provider.label}. There is no default.` });
    if (!name || !model) { return; }
    const endpoint = provider.label === 'local' ? await vscode.window.showInputBox({ title: 'Local endpoint', prompt: 'http://127.0.0.1:<port>/v1/chat/completions' }) : undefined;
    if (provider.label === 'local' && !endpoint) { return; }
    const detail = provider.label === 'local' ? 'ReqVerdict cannot check whether the local server uses the network. Deny its external traffic yourself.'
      : 'Requests leave this computer only after you confirm each one. Your provider account is charged.';
    if (await vscode.window.showWarningMessage(`Save the AI profile ${name}?`, { modal: true, detail }, 'Save') !== 'Save') { return; }
    const old = (await this.status()).profiles[name];
    await this.c.core.call('ai.configure', { name, provider: provider.label, model, ...(endpoint ? { endpoint } : {}) });
    if (old && old.provider !== provider.label) { await this.secrets.delete(this.secret(old.provider, name)); }
    await this.c.refresh();
  }

  async setKey(replace: boolean): Promise<void> {
    const p = await this.profile(true);
    if (!p) { return; }
    const id = this.secret(p.provider, p.name);
    const exists = await this.secrets.get(id) !== undefined;
    if (exists !== replace) { throw new CoreError(exists ? 'A key is already stored for this profile.' : 'No key is stored for this profile.', 'KEY_STATE', exists ? 'Use Replace Key.' : 'Use Set Key.'); }
    const key = await vscode.window.showInputBox({ title: `API key for ${p.provider}, profile ${p.name}`, password: true, ignoreFocusOut: true, prompt: 'Stored in the secret storage of VS Code only.' });
    if (key?.trim()) {
      await this.secrets.store(id, key.trim());
      void vscode.window.showInformationMessage(`The key for ${p.name} is stored.`);
    }
  }

  async deleteKey(): Promise<void> {
    const p = await this.profile(true);
    if (!p || await vscode.window.showWarningMessage(`Delete the key of ${p.name}?`, { modal: true, detail: 'Requests with this profile stop working. The key stays valid at the provider until you revoke it there.' }, 'Delete') !== 'Delete') { return; }
    await this.secrets.delete(this.secret(p.provider, p.name));
    void vscode.window.showInformationMessage(`The key for ${p.name} was deleted.`);
  }

  async test(): Promise<void> {
    const p = await this.profile();
    const done = p && await this.request(p, { action: 'test-connection' });
    if (done) { void vscode.window.showInformationMessage(done.result.message); }
  }

  async cancel(): Promise<void> { await this.c.core.call('ai.cancel'); }

  async assist(): Promise<void> {
    const p = await this.profile();
    if (!p) { return; }
    const action = await vscode.window.showQuickPick(Object.entries((await this.status()).actions).map(([label, description]) => ({ label, description })), { title: 'AI action' });
    if (!action) { return; }
    const drafts = this.c.state?.draft ?? [];
    const items = action.label === 'draft-criteria' ? drafts.map(d => ({ label: d.id, description: d.text }))
      : action.label === 'explain-finding' ? (this.c.state?.evaluation.requirements ?? []).filter(r => r.reasons.length).map(r => ({ label: r.id, description: r.state }))
        : drafts.flatMap(d => d.criteria.map(k => ({ label: k, description: d.text })));
    const target = await vscode.window.showQuickPick(items, { title: 'Item to send' });
    if (!target) { return; }
    const done = await this.request(p, { action: action.label, target: target.label });
    if (!done) { return; }
    const origin = `Suggestion from ${done.result.provenance.provider} ${done.result.provenance.model}. It is not verified and has no authority.`;
    if (action.label === 'explain-finding') {
      await this.page('ai-answer.txt', [origin, '', done.result.answer.explanation, '', ...done.result.answer.checks.map((x: string) => `Check: ${x}`)].join('\n'));
      return;
    }
    const usable = (done.choices ?? []).map((x, i) => ({ label: `${i + 1}`, description: x.change, detail: x.problem ? `Unusable: ${x.problem}` : undefined, problem: x.problem })).filter(x => !x.problem);
    if (!usable.length) { void vscode.window.showInformationMessage('No usable suggestion was returned. The draft is unchanged.'); return; }
    const picked = await vscode.window.showQuickPick(usable, { canPickMany: true, title: 'Add to the draft', placeHolder: origin, ignoreFocusOut: true });
    if (!picked?.length) { return; }
    await this.c.core.call('ai.accept', { token: done.token, numbers: picked.map(x => x.label) });
    await this.c.refresh();
    void vscode.window.showInformationMessage('Added to the draft. It needs the normal approvals.');
  }

  /** Preview, confirm, send once. The key goes to the local core over standard input for this request only. */
  private async request(p: { name: string; provider: string }, params: Record<string, unknown>): Promise<(Finished & { token: string }) | undefined> {
    const key = p.provider === 'local' ? undefined : await this.secrets.get(this.secret(p.provider, p.name));
    if (p.provider !== 'local' && !key) { throw new CoreError('No key is stored for this profile, so nothing was sent.', 'KEY_MISSING', 'Set a key first.'); }
    const shown = await this.c.core.call<Preview>('ai.prepare', { profile: p.name, ...params });
    await this.page('ai-request.txt', [`Destination: ${shown.destination}`, `Model: ${shown.model}`, `Headers, without authentication: ${JSON.stringify(shown.headers)}`,
      `Data categories: ${shown.data_categories.join(', ')}`, '', shown.payload || '(empty payload)'].join('\n'));
    const detail = `Provider: ${shown.provider}\nModel: ${shown.model}\nDestination: ${shown.destination}\nData: ${shown.data_categories.join(', ')}\nInput: ${shown.input_bytes} bytes, at most about ${shown.input_tokens_estimate} tokens\nMaximum output: ${shown.max_output_tokens} tokens\n\nThe exact payload is open in the editor. ${shown.note}`;
    if (await vscode.window.showWarningMessage('Send exactly this request?', { modal: true, detail }, 'Send') !== 'Send') { return undefined; }
    const answer = new Promise<Finished>(resolve => { this.c.answered = resolve; });
    try { await this.c.core.call('ai.send', { token: shown.token, ...(key ? { key } : {}) }); } catch (error) { this.c.answered = undefined; throw error; }
    const done = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `Waiting for ${shown.provider}`, cancellable: true }, (_progress, token) => {
      token.onCancellationRequested(() => void this.cancel());
      return answer;
    });
    if (done.error) { throw new CoreError(done.error.message, done.error.code, done.error.action); }
    return { ...done, token: shown.token };
  }
}
