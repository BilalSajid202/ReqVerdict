/** The parts of the core protocol that the editor reads. */
export interface Place { sheet?: string; row?: number; cells?: string; line?: number; end_line?: number; pointer?: string }
export interface Source { file: string; locations?: Place[] }
export interface Reason { code: string; state: string; message: string; action: string; criterion?: string; item?: string; detail?: string; finding?: string }
export interface Outcome { type: string; value?: unknown; name?: string }
export interface Rule { id: string; condition: string; expected: string; source: Place[] | null }
export interface Case {
  id: string; symbol: string; path: string; input: Record<string, unknown>; expected: Outcome; observed: Outcome | null; rules: string[];
  status: string; code: string | null; current: boolean; duration_ms: number | null; run: string | null;
}
export interface MappedTest { id: string; status: string; code: string | null; current: boolean; duration_ms?: number | null; run: string | null; original?: string | null }
export interface Criterion {
  id: string; key: string; kind: string; text: string; state: string; cases: Case[]; cases_total?: number; tests: MappedTest[]; rules: Rule[];
  manual: { outcome: string; reviewer: string; current: boolean } | null;
}
export interface Requirement { id: string; priority: string | null; text: string; state: string; source: Source | null; reasons: Reason[]; criteria: Criterion[] }
export interface Blocker { code: string; message: string; action: string }
export interface Finding { id: string; code: string; path: string; message: string; old_line: number | null; new_line: number | null }
export interface Evaluation {
  project: string; baseline: string | null; verdict: string; applicable: number; verified: number; failed: number; unresolved: number; generated_utc: string;
  requirements: Requirement[]; blockers: Blocker[]; excluded: { requirement: string; reason: string; reviewer: string }[]; findings: Finding[];
  identity: { content: string | null; runs: { id: string; stale: string[]; trust: string; isolated: boolean; full: boolean; ended_utc: string | null }[] };
  policy: { output_paths: string[] };
}
export interface RuleFinding { code: string; severity: string; requirement: string; criterion: string | null; message: string; sources: Place[] }
export interface Position { path: string; line: number }
export interface State {
  evaluation: Evaluation; analysis: { blocking: number; suggestions: number; findings: RuleFinding[] }; draft: { id: string; text: string; source: Source | null; criteria: string[] }[];
  profiles: Record<string, { runner: string }>; symbols: Record<string, Position>; tests: Record<string, Position>;
  problems: { code: string; message: string; path?: string; line?: number }[]; network: string;
}

export function outcomeText(value: Outcome | null): string {
  if (!value) { return 'none'; }
  return value.type === 'raises' ? `raises ${String(value.value)}` : value.value === undefined ? value.name ?? 'None' : String(value.value);
}

export function placeText(place: Place): string {
  if (place.sheet) { return place.cells ? `${place.sheet}!${place.cells}` : place.row ? `${place.sheet}!${place.row}` : place.sheet; }
  return place.line ? `line ${place.line}` : place.pointer ?? 'location unknown';
}
