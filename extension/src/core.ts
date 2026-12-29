/** Owns the one local core process and speaks JSON-RPC 2.0 to it over standard input and output. */
import { ChildProcessWithoutNullStreams, spawn } from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';

export const PROTOCOL = 1;
const LIMIT = 1024 * 1024;
const HANDSHAKE_MS = 20_000;

export class CoreError extends Error {
  constructor(message: string, readonly code: string, readonly action = '', readonly details: Record<string, unknown> = {}) { super(message); }
}

type Pending = { resolve(value: unknown): void; reject(error: Error): void };

/** Look the program up ourselves. Windows would otherwise try the current folder first, which a repository controls. */
export function findCore(configured: string, folders: readonly string[], environment = process.env): string | undefined {
  const names = process.platform === 'win32' ? ['reqverdict.exe'] : ['reqverdict'];
  const outside = (file: string): boolean => !folders.some(f => {
    const rel = path.relative(f, file);
    return !rel.startsWith('..') && !path.isAbsolute(rel);
  });
  const usable = (file: string): boolean => { try { return fs.statSync(file).isFile(); } catch { return false; } };
  if (configured) { return path.isAbsolute(configured) && usable(configured) ? configured : undefined; }
  const search = Object.entries(environment).find(([k]) => k.toUpperCase() === 'PATH')?.[1] ?? '';
  for (const folder of search.split(path.delimiter)) {
    for (const name of names) {
      const file = path.join(folder.replace(/^"|"$/g, ''), name);
      if (path.isAbsolute(file) && outside(file) && usable(file)) { return file; }
    }
  }
  return undefined;
}

export class Core {
  private child?: ChildProcessWithoutNullStreams;
  private pending = new Map<number, Pending>();
  private next = 1;
  /** Counts every launch, so tests can prove that Restricted Mode starts nothing. */
  static launches = 0;

  constructor(private readonly folder: string, private readonly onEvent: (method: string, params: any) => void, private readonly onExit: (reason: string) => void) {}

  get running(): boolean { return this.child !== undefined; }

  async start(program: string): Promise<void> {
    await this.stop();
    Core.launches++;
    fs.mkdirSync(this.folder, { recursive: true });
    const child = spawn(program, ['rpc'], { cwd: this.folder, shell: false, windowsHide: true });
    this.child = child;
    const parts: Buffer[] = [];
    let size = 0;
    let errors = '';
    child.stdout.on('data', (chunk: Buffer) => {
      for (let start = 0; ;) {
        const end = chunk.indexOf(10, start);
        const piece = chunk.subarray(start, end < 0 ? undefined : end);
        size += piece.length;
        if (size > LIMIT) { this.fail(child, 'The core sent a message larger than 1 MiB.'); return; }
        parts.push(piece);
        if (end < 0) { return; }
        const line = Buffer.concat(parts).toString('utf8');
        parts.length = size = 0;
        start = end + 1;
        this.receive(child, line);
      }
    });
    child.stderr.on('data', (chunk: Buffer) => { errors = (errors + chunk.toString('utf8')).slice(-2000); });
    child.stdin.on('error', () => undefined); // The exit handler reports the reason.
    child.on('error', error => this.fail(child, `The core could not be started: ${error.message}`));
    // 'close' comes after the last error text has arrived, 'exit' may come before it.
    child.on('close', code => this.fail(child, `The core stopped with code ${code}.${errors ? ' ' + errors.trim().split('\n').pop() : ''}`));
    const timer = setTimeout(() => this.fail(child, 'The core did not answer in time.'), HANDSHAKE_MS);
    try {
      await this.call('initialize', { protocol_version: PROTOCOL, client: 'vscode' });
    } catch (error) {
      this.fail(child, (error as Error).message);
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  private receive(child: ChildProcessWithoutNullStreams, line: string): void {
    let message: any;
    try { message = JSON.parse(line); } catch { message = undefined; }
    if (message?.jsonrpc !== '2.0') { this.fail(child, 'The core sent a message that is not JSON-RPC.'); return; }
    if (typeof message.method === 'string') { this.onEvent(message.method, message.params); return; }
    const waiting = this.pending.get(message.id);
    this.pending.delete(message.id);
    if (!waiting) { return; }
    if (message.error) {
      const data = message.error.data ?? {};
      waiting.reject(new CoreError(message.error.message, data.code ?? 'RPC_ERROR', data.action ?? '', data.details ?? {}));
    } else {
      waiting.resolve(message.result);
    }
  }

  private fail(child: ChildProcessWithoutNullStreams, reason: string): void {
    if (this.child !== child) { return; }
    this.child = undefined;
    child.kill();
    for (const waiting of this.pending.values()) { waiting.reject(new CoreError(reason, 'CORE_STOPPED', 'Run "ReqVerdict: Restart Core".')); }
    this.pending.clear();
    this.onExit(reason);
  }

  call<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    const child = this.child;
    if (!child) { return Promise.reject(new CoreError('The ReqVerdict core is not running.', 'CORE_STOPPED', 'Run "ReqVerdict: Restart Core".')); }
    const id = this.next++;
    const line = Buffer.from(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n', 'utf8');
    if (line.length > LIMIT) { return Promise.reject(new CoreError('The request is larger than 1 MiB.', 'TOO_LARGE')); }
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { resolve: resolve as (value: unknown) => void, reject });
      child.stdin.write(line);
    });
  }

  /** Closing standard input lets the core cancel its own run and leave. It is stopped only when it does not. */
  async stop(): Promise<void> {
    const child = this.child;
    if (!child) { return; }
    this.child = undefined;
    for (const waiting of this.pending.values()) { waiting.reject(new CoreError('The core was stopped.', 'CORE_STOPPED')); }
    this.pending.clear();
    await new Promise<void>(resolve => {
      const timer = setTimeout(() => { child.kill(); resolve(); }, 5_000);
      child.once('exit', () => { clearTimeout(timer); resolve(); });
      child.stdin.end();
    });
  }
}
