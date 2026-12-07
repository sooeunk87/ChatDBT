export type SqlDialect = "sqlite" | "mariadb" | "mysql"
export type Project = { id: string; name: string; created_at: string }
export type Cell = string | number | boolean | null | { blob_bytes: number } | { integer64: string }
export type Result = { columns: string[]; rows: Cell[][]; truncated: boolean; elapsed_ms?: number; sql?: string }
export type RowValue = { column: string; value: Cell }
export type BatchInput = { synthetic: boolean; changes: { action: string; table: string; key: RowValue[]; values: RowValue[] }[];
  matching: { action: string; table: string; where: { column: string; op: string; value: Cell }[]; values: RowValue[] } | null;
  inserts?: { table: string; columns: string[]; rows: Cell[][] }[] }
export type DataProposal =
  { request_id: string; kind: 'row' | 'sql'; payload: object; preview: { changed: number } } |
  { request_id: string; kind: 'batch'; payload: BatchInput; preview: { changed: number; matched: number; targets: RowValue[][] } }
export type DataEvent = { tool: 'build_database'; result: { built_version: number } } | { tool: 'query_database'; result: Result }
export type Analysis = { state: 'clear' | 'assumptions' | 'ambiguity' | 'conflict'; assumptions: string[];
  unverified?: number;
  closed?: 'resolved' | 'cancelled'; conflicts: { title: string; quotes: string[]; reason: string; options: string[]; question: string }[];
  coverage?: { quote: string; status: 'covered' | 'partial' | 'missing' | 'application' | 'unknown'; detail: string }[] }
export type Work = { status: 'applied' | 'confirmation' | 'cancelled' | 'failed' | 'analysis'; changes?: string[]; risks?: string[]; errors?: string[];
  analysis?: Analysis;
  data_events?: DataEvent[]; data_proposal?: DataProposal; data_outcome?: { changed?: number } }
export type Turn = { request_id: string; message: string; status: 'pending' | 'failed' | 'completed'; reply: string | null; work?: Work | null }
export type Health = { status: 'ok'; ai_configured: boolean; model: string; auth_required?: boolean }

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

export async function api<T>(path: string, method = 'GET', body?: object): Promise<T> {
  const res = await fetch('/api' + path, {
    method,
    ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  })
  if (res.status === 401 && window.location.pathname !== '/login') window.location.replace('/login')
  if (res.status === 204) return undefined as T
  const data = await res.json().catch(() => null)
  if (!res.ok) {
    throw new ApiError(res.status, typeof data?.detail === 'string' ? data.detail : '요청을 처리하지 못했습니다.')
  }
  if (data === null) throw new Error('서버 답변을 읽지 못했습니다.')
  return data as T
}

export function confirmFileImport(token: string, name: string, destinationId?: string) {
  return destinationId
    ? api<Project>('/projects/' + destinationId + '/imports/confirm', 'POST', { token })
    : api<Project>('/imports/confirm', 'POST', { token, name })
}
