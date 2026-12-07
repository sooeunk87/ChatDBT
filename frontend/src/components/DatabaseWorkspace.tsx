import { DummyDataDialog } from './DummyDataDialog'
import { DatabaseImport } from './DatabaseImport'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Check, Copy, Database, Download, Play, Sparkles, RotateCcw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { api, type Cell, type DataProposal, type Result } from '@/lib/api'
import { SqlEditor } from './SqlEditor'

type Status = { status: 'built' | 'unbuilt' | 'outdated'; design_version: number; built_version: number | null; built_at: string | null; revision: number | null }
type Column = { read_only?: boolean; source?: { type: string }; name: string; type: string; nullable: boolean; pk: number; default: string | null }
type Table = { name: string; columns: Column[]; primary_key: string[] }
type Page = Result & { total: number; revision: number; table: Table }
type ValueInput = { mode: 'omit' | 'value' | 'null'; text: string }
type Editor = { action: 'insert' | 'update' | 'delete'; row?: Cell[]; values: Record<string, ValueInput>; requestId: string; revision: number }
const emptyInput: ValueInput = { mode: 'omit', text: '' }
const errorText = (error: unknown) => error instanceof Error ? error.message : '요청에 실패했습니다.'
const scalar = (value: Cell): value is string | number | boolean | null => typeof value !== 'object' || value === null
const stableKey = (value: Cell) => scalar(value) && value !== null && (typeof value !== 'number' || !Number.isInteger(value) || Number.isSafeInteger(value))
const editableKey = (value: Cell, sourceType?: string) =>
  value && typeof value === 'object' && 'integer64' in value && sourceType === 'BIGINT' ? value.integer64 : value
const valueText = (value: Cell) => value !== null && typeof value === 'object'
  ? 'integer64' in value ? value.integer64 : `BLOB (${value.blob_bytes} B)` : String(value)

export function ResultGrid({ result, actions, offset = 0, primaryKey = [] }: { result: Result;
  actions?: (row: Cell[]) => ReactNode; offset?: number; primaryKey?: string[] }) {
  const [detail, setDetail] = useState<{ column: string; value: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { if (detail && !dialog.current?.open) dialog.current?.showModal() }, [detail])
  return <div className="db-results">
    {result.sql && <details className="query-source"><summary>실행된 SQL</summary>
      <Button size="icon" variant="ghost" aria-label="실행 SQL 복사" onClick={async () => {
        try { await navigator.clipboard.writeText(result.sql!); setCopied(true) } catch { setCopied(false) }
      }}>{copied ? <Check /> : <Copy />}</Button><pre>{result.sql}</pre>
    </details>}
    {result.elapsed_ms !== undefined && <p className="result-meta">{result.rows.length}행 표시 <span>실행 시간 {result.elapsed_ms} ms</span></p>}
    <div className="db-scroll" role="region" aria-label="데이터 그리드" tabIndex={0}><table><thead><tr>
      <th className="row-index" scope="col" aria-label="행 번호">#</th>
      {result.columns.map((column, index) => <th key={index} scope="col">{column}
        {primaryKey.includes(column) && <span className="key-marker" title="기본키">PK</span>}
      </th>)}
      {actions && <th scope="col">행 작업</th>}
    </tr></thead><tbody>
      {result.rows.map((row, index) => <tr key={index}><th scope="row" className="row-index">{offset + index + 1}</th>
        {row.map((value, col) => <td key={col}>
        {value === null ? <em className="null-value">NULL</em> :
          value === '' ? <em className="muted">빈 문자열</em> :
          typeof value === 'string' && (value.length > 24 || value.includes('\n')) ?
            <button className="cell-expand" title="전체 값 보기" onClick={() => setDetail({ column: result.columns[col], value })}>
              {value}
            </button> : valueText(value)}
      </td>)}{actions && <td>{actions(row)}</td>}</tr>)}
    </tbody></table></div>
    {!result.rows.length && <p className="muted">조회된 데이터가 없습니다.</p>}
    {result.truncated && <p className="muted">결과 제한으로 일부 행만 표시합니다.</p>}
    {detail && <dialog ref={dialog} aria-label={detail.column + ' 전체 값'} onCancel={event => { event.preventDefault(); setDetail(null) }}>
      <div className="dialog-header"><h2>{detail.column}</h2><Button variant="outline" onClick={() => setDetail(null)}>닫기</Button></div>
      <pre className="cell-detail">{detail.value}</pre>
    </dialog>}
  </div>
}

function inputValue(input: ValueInput, column: Column) {
  if (input.mode === 'null') return null
  if (column.type === 'TEXT' || column.source?.type === 'BIGINT') return input.text
  if (column.type === 'BLOB') throw new Error('이 입력 화면에서는 BLOB 값을 변경할 수 없습니다.')
  if (!input.text.trim()) throw new Error(`${column.name}: 숫자를 입력해 주세요.`)
  const number = Number(input.text)
  if (!Number.isFinite(number) || (column.type === 'INTEGER' && !Number.isSafeInteger(number)))
    throw new Error(`${column.name}: 저장할 수 있는 숫자를 입력해 주세요.`)
  return number
}

export function DatabaseWorkspace({ projectId, mode, refreshToken, onDatabaseChange, onGenerateDummy, dummyBlocked, dummyPending }: { projectId: string; mode: 'data' | 'sql';
  refreshToken: unknown; onDatabaseChange: () => void
  onGenerateDummy: (table: string, count: number, conditions: string) => void; dummyBlocked: boolean; dummyPending: boolean }) {
  const root = '/projects/' + projectId + '/database'
  const [showDummy, setShowDummy] = useState(false)
  const [importTable, setImportTable] = useState<string | null>(null)
  const [status, setStatus] = useState<Status | null>(null)
  const [tables, setTables] = useState<Table[]>([])
  const [table, setTable] = useState('')
  const [offsets, setOffsets] = useState([0])
  const offset = offsets.at(-1) ?? 0
  const [page, setPage] = useState<Page | null>(null)
  const [editor, setEditor] = useState<Editor | null>(null)
  const [sql, setSql] = useState('')
  const [result, setResult] = useState<Result | null>(null)
  const [proposal, setProposal] = useState<DataProposal | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [reload, setReload] = useState(0)
  const refresh = () => setReload(value => value + 1)

  useEffect(() => {
    let active = true
    api<Status>(root).then(async next => {
      if (!active) return
      setStatus(next)
      if (mode === 'data' && (next.status === 'built' || next.status === 'outdated')) {
        const schema = await api<{ tables: Table[] }>(root + '/schema')
        if (!active) return
        setTables(schema.tables)
        setTable(current => schema.tables.some(item => item.name === current) ? current : schema.tables[0]?.name ?? '')
      } else { setTables([]); setTable(''); setPage(null) }
    }).catch(reason => { if (active) setError(errorText(reason)) })
    return () => { active = false }
  }, [root, mode, refreshToken, reload])

  useEffect(() => {
    if (!table || mode !== 'data') return
    let active = true
    api<Page>(root + '/rows/' + encodeURIComponent(table) + '?offset=' + offset).then(next => {
      if (active) setPage(next)
    }).catch(reason => { if (active) setError(errorText(reason)) })
    return () => { active = false }
  }, [root, table, offset, mode, refreshToken, reload])

  async function run(task: () => Promise<void>) {
    if (busy) return
    setBusy(true); setError(''); setMessage('')
    try { await task() } catch (reason) { setError(errorText(reason)) } finally { setBusy(false) }
  }

  function edit(action: Editor['action'], row?: Cell[]) {
    if (page) setEditor({ action, row, values: {}, requestId: crypto.randomUUID(), revision: page.revision })
  }

  async function saveRow() {
    if (!page || !editor) return
    const values = Object.entries(editor.values).filter(([, input]) => input.mode !== 'omit')
      .map(([column, input]) => ({ column, value: inputValue(input, page.table.columns.find(col => col.name === column)!) }))
    const key = editor.row ? page.table.primary_key.map(column => {
      const value = editableKey(editor.row![page.columns.indexOf(column)], page.table.columns.find(col => col.name === column)?.source?.type)
      if (!stableKey(value)) throw new Error('이 행을 안전하게 식별할 수 없습니다.')
      return { column, value }
    }) : []
    const outcome = await api<{ changed: number }>(root + '/rows', 'POST',
      { request_id: editor.requestId, revision: editor.revision, action: editor.action, table, key, values })
    setEditor(null); setOffsets([0]); refresh()
    setMessage(`${outcome.changed}개 행을 변경했습니다.`)
  }

  const built = status?.status === 'built' || status?.status === 'outdated'
  const runQuery = () => void run(async () => {
    if (!sql.trim() || proposal) return
    setResult(null); setResult(await api<Result>(root + '/query', 'POST', { sql }))
  })
  return <section className="db-workspace" aria-label={mode === 'data' ? '실제 데이터 관리' : '실제 SQL 실행'}>
    {importTable && <DatabaseImport target={{ projectId, table: importTable }} close={() => setImportTable(null)}
      openProject={() => setImportTable(null)} inserted={counts => {
        setImportTable(null); setMessage(`${counts.row_count}행을 등록했습니다.`); refresh(); onDatabaseChange()
      }} />}

    <header className="db-toolbar db-status-bar">
      <strong><Database size={15} />{status ? { built: '구축 완료', unbuilt: '미구축', outdated: '설계 변경 미반영' }[status.status] : 'DB 상태 확인 중…'}</strong>
      {built && <span className="muted">적용 버전 {status.built_version} / 설계 버전 {status.design_version} · {new Date(status.built_at!).toLocaleString()}</span>}
      {status?.status === 'unbuilt' && <Button disabled={busy || !status.design_version} onClick={() => void run(async () => {
        try { setStatus(await api<Status>(root + '/build', 'POST')) } finally { refresh(); onDatabaseChange() }
      })}>DB 구축</Button>}
      {status?.status === 'outdated' && <Button variant="outline" disabled={busy} onClick={() => void run(async () => {
        setStatus(await api<Status>(root + '/apply', 'POST')); setEditor(null); refresh(); onDatabaseChange()
      })}>안전한 설계 변경 적용</Button>}
      {built && <a className="db-download" href={'/api' + root + '/download'} download><Download size={14} /> DB 다운로드</a>}
    </header>
    {error && <p className="notice" role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {status?.status === 'unbuilt' && <p className="muted">{status.design_version ?
      '검증된 설계에서 프로젝트 전용 SQLite 파일을 만듭니다.' : '설계를 먼저 생성해 주세요.'}</p>}
    {built && mode === 'data' && <>
      <div className="db-toolbar">
        <label>실제 테이블 <select value={table} onChange={event => {
          setTable(event.target.value); setPage(null); setOffsets([0]); setEditor(null); setError('')
        }}>{tables.map(item => <option key={item.name}>{item.name}</option>)}</select></label>
        <Button variant="outline" disabled={busy} onClick={() => { setEditor(null); refresh() }}><RotateCcw /> 새로고침</Button>
        <Button disabled={!page || busy} onClick={() => edit('insert')}>행 추가</Button>
        <Button variant="outline" disabled={!table || busy || !!editor} onClick={() => setImportTable(table)}>Excel·CSV 일괄 등록</Button>
        <Button variant="outline" disabled={!table || busy || !!editor || dummyBlocked || dummyPending}
          onClick={() => setShowDummy(true)}><Sparkles /> 더미 데이터 생성</Button>
        {dummyPending && <span className="muted" role="status">더미 데이터를 생성하고 있습니다…</span>}
      </div>
      {showDummy && <DummyDataDialog tables={tables.map(item => item.name)} initialTable={table}
        close={() => setShowDummy(false)} generate={(target, count, conditions) => {
          setShowDummy(false)
          onGenerateDummy(target, count, conditions)
        }} />}
      {page && <>
        <details><summary>컬럼 정보</summary><ul>{page.table.columns.map(col => <li key={col.name}>
          {col.name} · {col.type}{col.source && col.source.type !== col.type && " · 원본 " + col.source.type} {col.pk > 0 && `· PK ${col.pk}`} {!col.nullable && '· NOT NULL'}
          {col.default !== null && ' · DEFAULT ' + col.default}
        </li>)}</ul></details>
        <ResultGrid result={page} offset={offset} primaryKey={page.table.primary_key} actions={row => {
          const allowed = page.table.primary_key.length > 0 &&
            page.table.primary_key.every(column => stableKey(editableKey(row[page.columns.indexOf(column)], page.table.columns.find(col => col.name === column)?.source?.type)))
          return <div className="db-toolbar">
            <Button variant="outline" disabled={!allowed || busy} onClick={() => edit('update', row)}>수정</Button>
            <Button variant="outline" disabled={!allowed || busy} onClick={() => edit('delete', row)}>삭제</Button>
          </div>
        }} />
        <div className="db-toolbar">
          <Button variant="outline" disabled={offsets.length < 2} onClick={() => { setEditor(null); setOffsets(offsets.slice(0, -1)) }}>이전</Button>
          <span>{page.rows.length ? offset + 1 : 0}–{offset + page.rows.length} / 전체 {page.total}행</span>
          <Button variant="outline" disabled={!page.rows.length || offset + page.rows.length >= page.total}
            onClick={() => { setEditor(null); setOffsets([...offsets, offset + page.rows.length]) }}>다음</Button>
        </div>
        {editor && <form className="db-editor" onSubmit={event => { event.preventDefault(); void run(saveRow) }}>
          <strong>{{ insert: '행 추가', update: '행 수정', delete: '행 삭제 확인' }[editor.action]} · {table}</strong>
          {editor.row && <p className="muted">{page.table.primary_key.map(col =>
            `${col}=${JSON.stringify(editor.row![page.columns.indexOf(col)])}`).join(', ')}</p>}
          {editor.action !== 'delete' && page.table.columns.map(col => {
            if (col.read_only) return null
            const index = page.columns.indexOf(col.name)
            const value = editor.values[col.name] ?? { ...emptyInput, text: editor.row?.[index] == null ? '' : valueText(editor.row[index]) }
            const update = (input: ValueInput) => setEditor({ ...editor, values: { ...editor.values, [col.name]: input } })
            return <div className="db-toolbar" key={col.name}>
              <label>{col.name} ({col.type}) <select aria-label={col.name + ' 입력 방식'} value={value.mode}
                onChange={event => update({ ...value, mode: event.target.value as ValueInput['mode'] })}>
                <option value="omit">{editor.action === 'insert' ? '생략 (기본값)' : '그대로 유지'}</option>
                {col.type !== 'BLOB' && <option value="value">값 입력</option>}
                {col.nullable && !col.pk && <option value="null">NULL</option>}
              </select></label>
              {value.mode === 'value' && <input aria-label={col.name + ' 값'} value={value.text}
                onChange={event => update({ ...value, text: event.target.value })} />}
            </div>
          })}
          <div className="db-toolbar"><Button variant="outline" disabled={busy} onClick={() => setEditor(null)}>취소</Button>
            <Button type="submit" variant={editor.action === 'delete' ? 'destructive' : 'default'} disabled={busy}>적용</Button></div>
        </form>}
      </>}
    </>}
    {built && mode === 'sql' && <>
      <div className="sql-query-heading"><strong>쿼리 편집기</strong><span className="muted">실제 SQLite · Ctrl + Enter로 조회</span></div>
      <SqlEditor value={sql} label="실제 DB에 실행할 SQL" onChange={next => { setSql(next); setResult(null) }}
        onRun={runQuery} disabled={!!proposal || busy} />
      <div className="db-toolbar">
        <Button disabled={busy || !sql.trim() || !!proposal} onClick={runQuery}><Play /> 조회 실행</Button>
        <Button variant="outline" disabled={busy || !sql.trim() || !!proposal} onClick={() => void run(async () => {
          setResult(null); setProposal(await api<DataProposal>(root + '/sql-proposals', 'POST', { sql, request_id: crypto.randomUUID() }))
        })}>변경 미리보기</Button>
      </div>
      {result && <ResultGrid result={result} />}
      {proposal && <section className="db-editor" aria-label="SQL 변경 확인">
        <pre>{sql}</pre><p>예상 변경 {proposal.preview.changed}행</p>
        <div className="db-toolbar">{[false, true].map(approve => <Button key={String(approve)} disabled={busy}
          variant={approve ? 'destructive' : 'outline'} onClick={() => void run(async () => {
            const outcome = await api<{ changed?: number; elapsed_ms?: number }>(root + '/proposals/' + proposal.request_id, 'POST', { approve })
            setProposal(null); refresh()
            setMessage(approve ? `${outcome.changed}행 변경 · ${outcome.elapsed_ms} ms` : '변경을 취소했습니다.')
          })}>{approve ? '변경 실행' : '취소'}</Button>)}</div>
      </section>}
    </>}
  </section>
}
