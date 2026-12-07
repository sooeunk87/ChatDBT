import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import { api, confirmFileImport, type Project } from '@/lib/api'

const types = ['TEXT', 'INTEGER', 'REAL', 'NUMERIC', 'BOOLEAN', 'DATE', 'TIME', 'DATETIME']
type Row = { row: number; values: (string | null)[] }
type Problem = { sheet?: string; row: number; column: string | number | null; message: string }
type Sheet = {
  sheet: number; name: string; table: string; hidden: boolean; row_count: number; warnings: string[]
  columns: { original: string | null; name: string; type: string; warning: string | null }[]
  preview: Row[]; errors: Problem[]; error_count: number; mapping?: (string | null)[]
}
type Inspection = {
  ticket: string; filename: string; encoding: string | null; delimiter: string | null; sheets: Sheet[]
  target?: { name: string; columns: string[] }
}
type Draft = { sheet: number; name: string; columns: string[]; types: string[]; primary_key: number[] }
type Key = { sheet: number; column: number }
type Relation = Key & { parent_sheet: number; parent_column: number }
type Candidates = { keys: Key[]; relations: Relation[] }
type Counts = { row_count: number; table_count: number }
type Validation = Counts & {
  token: string | null; errors: Problem[]; error_count: number
  preview: { sheet: string; table: string; columns: string[]; rows: Row[] }[]
}
export type TabularOutcome = { counts: Counts; project?: Project }
export type ImportTarget = { projectId: string; table: string }

function Preview({ columns, rows, errors }: { columns: string[]; rows: Row[]; errors: Problem[] }) {
  if (!rows.length) return <p className="muted">표시할 데이터 행이 없습니다.</p>
  const invalid = new Set(errors.map(error => error.row))
  return <div className="db-scroll tabular-preview" role="region" aria-label="데이터 미리보기" tabIndex={0}>
    <table><thead><tr><th scope="col">원본 행</th>{columns.map((column, i) => <th scope="col" key={i}>{column}</th>)}</tr></thead>
      <tbody>{rows.map(row => <tr key={row.row} className={invalid.has(row.row) ? 'tabular-invalid' : undefined}>
        <th scope="row">{row.row}{invalid.has(row.row) && ' · 오류'}</th>
        {row.values.map((value, i) => <td key={i}>{value === null ? <em className="muted">NULL</em> :
          value === '' ? <em className="muted">빈 문자열</em> : value}</td>)}
      </tr>)}</tbody>
    </table>
  </div>
}

function Errors({ errors, count }: { errors: Problem[]; count: number }) {
  if (!count) return null
  return <div className="notice" role="alert">
    <strong>오류 {count.toLocaleString()}건</strong>
    <div className="db-scroll tabular-preview" tabIndex={0} aria-label="오류 상세">
      <table><thead><tr><th>시트</th><th>행</th><th>컬럼</th><th>원인</th></tr></thead>
        <tbody>{errors.map((error, i) => <tr key={i}><td>{error.sheet ?? '현재 시트'}</td><td>{error.row}</td>
          <td>{error.column ?? '행 전체'}</td><td>{error.message}</td></tr>)}</tbody>
      </table>
    </div>
    {count > errors.length && <p>처음 {errors.length}건을 표시합니다.</p>}
  </div>
}

export function TabularImport({ file, name, target, destinationId, close, openProject, inserted, onBusy, onResult }: {
  file: File; name: string; target?: ImportTarget; destinationId?: string; close: () => void
  openProject: (project: Project) => void; inserted?: (counts: Counts) => void; onBusy: (busy: boolean) => void; onResult: (result: TabularOutcome) => void
}) {
  const csv = /\.csv$/i.test(file.name)
  const [header, setHeader] = useState(true)
  const [encoding, setEncoding] = useState('auto')
  const [delimiter, setDelimiter] = useState('auto')
  const [empty, setEmpty] = useState('null')
  const [projectName, setProjectName] = useState(name)
  const [inspection, setInspection] = useState<Inspection | null>(null)
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [selected, setSelected] = useState<number[]>([])
  const [visible, setVisible] = useState(0)
  const [mappings, setMappings] = useState<Record<number, (string | null)[]>>({})
  const [candidates, setCandidates] = useState<Candidates | null>(null)
  const [links, setLinks] = useState<Relation[]>([])
  const [validation, setValidation] = useState<Validation | null>(null)
  const [done, setDone] = useState<TabularOutcome | null>(null)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const ticket = useRef<string | null>(null)
  const loading = useRef(false)
  const busy = !!status

  function forget() {
    if (ticket.current) void api<void>('/tabular/' + ticket.current, 'DELETE').catch(() => {})
    ticket.current = null
  }

  useEffect(() => () => forget(), [])

  function invalidateFile() {
    forget()
    setInspection(null); setValidation(null); setCandidates(null); setLinks([]); setError('')
  }

  async function run(message: string, action: () => Promise<void>) {
    if (loading.current) return
    loading.current = true; onBusy(true); setStatus(message); setError('')
    try {
      await action()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '가져오기에 실패했습니다.')
    } finally {
      loading.current = false; setStatus(''); onBusy(false)
    }
  }

  async function inspectFile() {
    invalidateFile()
    const params = new URLSearchParams({ header: String(header), encoding, delimiter, empty })
    if (target) { params.set('project_id', target.projectId); params.set('table', target.table) }
    if (file.size > 8 * 1024 * 1024) throw new Error('8 MiB 이하 파일을 선택해 주세요.')
    const response = await fetch('/api/tabular/inspect?' + params, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream', 'X-Import-Filename': encodeURIComponent(file.name) },
      body: file,
    })
    const result = await response.json()
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '파일을 분석하지 못했습니다.')
    const next: Inspection = result
    ticket.current = next.ticket
    const defaults = next.sheets.filter(sheet => !sheet.hidden && sheet.columns.length).map(sheet => sheet.sheet)
    const first = defaults[0] ?? next.sheets.find(sheet => sheet.columns.length)?.sheet ?? 0
    setInspection(next); setVisible(first)
    setSelected(target ? defaults.slice(0, 1) : defaults)
    setDrafts(next.sheets.map(sheet => ({ sheet: sheet.sheet, name: sheet.table,
      columns: sheet.columns.map(col => col.name), types: sheet.columns.map(col => col.type), primary_key: [] })))
    setMappings(Object.fromEntries(next.sheets.map(sheet => [sheet.sheet, sheet.mapping ?? []])))
  }

  function updateDraft(fn: (draft: Draft) => Draft, index = visible) {
    setValidation(null)
    setDrafts(items => items.map(draft => draft.sheet === index ? fn(draft) : draft))
  }

  function selectSheet(index: number) {
    setValidation(null); setCandidates(null)
    if (target) {
      setSelected([index]); setVisible(index)
    } else if (selected.includes(index)) {
      setSelected(selected.filter(value => value !== index))
      setLinks(items => items.filter(link => link.sheet !== index && link.parent_sheet !== index))
    } else {
      setSelected([...selected, index]); setVisible(index)
    }
  }

  function addRelation(link: Relation) {
    const parent = drafts.find(draft => draft.sheet === link.parent_sheet)
    if (!parent || parent.primary_key.length !== 1 || parent.primary_key[0] !== link.parent_column) {
      setError('먼저 참조할 기본키 후보를 적용해 주세요.')
      return
    }
    setError(''); setValidation(null)
    setLinks(items => items.some(item => JSON.stringify(item) === JSON.stringify(link)) ? items : [...items, link])
  }

  function label(key: Key) {
    const draft = drafts.find(item => item.sheet === key.sheet)
    return (draft?.name ?? '') + '.' + (draft?.columns[key.column] ?? '')
  }

  async function validate() {
    setValidation(null)
    setValidation(await api<Validation>('/tabular/' + ticket.current + '/validate', 'POST',
      target ? { sheet: visible, mapping: mappings[visible] } :
        { tables: drafts.filter(draft => selected.includes(draft.sheet)), relations: links }))
  }

  async function confirm() {
    if (!validation?.token) return
    let result: TabularOutcome
    if (target) {
      const response = await fetch('/api/projects/' + target.projectId + '/database/imports/' + validation.token, { method: 'POST' })
      const body = await response.json()
      if (!response.ok) {
        if (Array.isArray(body.detail?.errors)) {
          setValidation({ ...validation, token: null, errors: body.detail.errors, error_count: body.detail.error_count })
          throw new Error(body.detail.message)
        }
        throw new Error(typeof body.detail === 'string' ? body.detail : '일괄 등록에 실패했습니다.')
      }
      result = { counts: body }
    } else {
      const project = await confirmFileImport(validation.token, projectName.trim(), destinationId)
      result = { counts: validation, project }
    }
    setDone(result); onResult(result)
  }

  const sheet = inspection?.sheets.find(item => item.sheet === visible)
  const draft = drafts.find(item => item.sheet === visible)
  const sheetSelector = (children: ReactNode) => <fieldset disabled={busy} className="tabular-options">{children}</fieldset>

  if (done) return <section className="import-success" role="status">
    <h3>가져오기 완료</h3>
    <p>테이블 {done.counts.table_count}개 · {done.counts.row_count.toLocaleString()}행 등록</p>
    <Button onClick={() => done.project ? openProject(done.project) : inserted ? inserted(done.counts) : close()}>
      {done.project ? '프로젝트 열기' : '닫기'}
    </Button>
  </section>

  return <section className="tabular-import" aria-label="Excel 및 CSV 가져오기 설정">
    {sheetSelector(<>
      <label><input type="checkbox" checked={header} onChange={event => { setHeader(event.target.checked); invalidateFile() }} /> 첫 행을 컬럼명으로 사용</label>
      {csv && <>
        <label>인코딩 <select value={encoding} onChange={event => { setEncoding(event.target.value); invalidateFile() }}>
          <option value="auto">자동 감지</option><option value="utf8">UTF-8 / BOM</option><option value="cp949">CP949</option>
        </select></label>
        <label>구분자 <select value={delimiter} onChange={event => { setDelimiter(event.target.value); invalidateFile() }}>
          <option value="auto">자동 감지</option><option value="comma">쉼표</option><option value="semicolon">세미콜론</option><option value="tab">탭</option>
        </select></label>
        <label>빈 필드 <select value={empty} onChange={event => { setEmpty(event.target.value); invalidateFile() }}>
          <option value="null">NULL</option><option value="string">빈 문자열</option>
        </select></label>
      </>}
    </>)}
    {csv ? <p className="muted">빈 필드와 따옴표로 감싼 빈 필드에 같은 설정을 적용합니다.</p> :
      <p className="muted">빈 셀은 NULL입니다. 숫자에 Excel이 이미 잃은 자릿수는 복구할 수 없습니다. 숨겨진 시트는 직접 선택할 수 있습니다.</p>}
    <div className="db-toolbar">
      <Button variant="outline" disabled={busy} onClick={() => void run('파일을 분석하고 있습니다…', inspectFile)}>{inspection ? '다시 분석' : '파일 분석'}</Button>
    </div>
    {inspection && <>
      {csv && <p>인코딩 {inspection.encoding === 'cp949' ? 'CP949' : 'UTF-8'} · 구분자 {{
        comma: '쉼표', semicolon: '세미콜론', tab: '탭',
      }[inspection.delimiter as 'comma' | 'semicolon' | 'tab']}</p>}
      {!csv && sheetSelector(inspection.sheets.map(item => <label key={item.sheet}>
        <input type={target ? 'radio' : 'checkbox'} name={target ? 'append-sheet' : undefined}
          checked={selected.includes(item.sheet)} disabled={!item.columns.length} onChange={() => selectSheet(item.sheet)} />
        {item.name} · {item.row_count.toLocaleString()}행{item.hidden && ' · 숨김'}
      </label>))}
      {!csv && !target && <label>미리 볼 시트 <select value={visible} disabled={busy} onChange={event => setVisible(Number(event.target.value))}>
        {inspection.sheets.map(item => <option value={item.sheet} key={item.sheet}>{item.name}</option>)}
      </select></label>}
      {sheet && draft && <>
        <h3>{sheet.name} · {sheet.row_count.toLocaleString()}행</h3>
        {sheet.warnings.map(warning => <p className="notice" key={warning}>{warning}</p>)}
        <Errors errors={sheet.errors} count={sheet.error_count} />
        <Preview columns={sheet.columns.map(col => col.original || col.name)} rows={sheet.preview}
          errors={[...sheet.errors, ...(validation?.errors.filter(problem => problem.sheet === sheet.name) ?? [])]} />
        {sheetSelector(<>
          {!target && <label>테이블 이름 <input value={draft.name} maxLength={63}
            onChange={event => updateDraft(current => ({ ...current, name: event.target.value }))} /></label>}
          <div className="db-scroll tabular-preview">
            <table><thead><tr><th>원본 컬럼</th><th>{target ? '등록 대상 컬럼' : '컬럼명'}</th>
              {!target && <><th>자료형</th><th>기본키</th></>}</tr></thead>
              <tbody>{sheet.columns.map((col, i) => <tr key={i}>
                <th scope="row">{i + 1}. {col.original || col.name}{col.warning && <p className="muted">{col.warning}</p>}</th>
                {target ? <td><select aria-label={`컬럼 ${i + 1} 매핑`} value={mappings[visible]?.[i] ?? ''}
                  onChange={event => {
                    const values = [...mappings[visible]]
                    values[i] = event.target.value || null
                    setMappings(items => ({ ...items, [visible]: values })); setValidation(null)
                  }}>
                  <option value="">제외</option>
                  {inspection.target?.columns.map(name => <option key={name}>{name}</option>)}
                </select></td> : <>
                  <td><input aria-label={`컬럼 ${i + 1} 이름`} value={draft.columns[i]} maxLength={63}
                    onChange={event => updateDraft(item => ({ ...item, columns: item.columns.map((name, j) => i === j ? event.target.value : name) }))} /></td>
                  <td><select aria-label={`컬럼 ${i + 1} 자료형`} value={draft.types[i]}
                    onChange={event => updateDraft(item => ({ ...item, types: item.types.map((kind, j) => i === j ? event.target.value : kind) }))}>
                    {types.map(kind => <option key={kind}>{kind}</option>)}
                  </select></td>
                  <td><input type="checkbox" aria-label={`컬럼 ${i + 1} 기본키`} checked={draft.primary_key.includes(i)}
                    onChange={event => updateDraft(item => ({ ...item, primary_key: event.target.checked ? [...item.primary_key, i] : item.primary_key.filter(key => key !== i) }))} /></td>
                </>}
              </tr>)}</tbody>
            </table>
          </div>
        </>)}
      </>}
      {target ? <p className="muted">제외한 컬럼에는 DB 기본값 또는 자동 번호를 사용합니다. 연결한 빈 값에는 선택한 빈 필드 규칙을 적용합니다.</p> : <>
        <div className="db-toolbar">
          {[false, true].map(ai => <Button key={String(ai)} variant="outline" disabled={busy || !selected.length}
            onClick={() => void run(ai ? 'AI가 키 후보를 검토하고 있습니다…' : '키 후보를 검사하고 있습니다…', async () =>
              setCandidates(await api<Candidates>('/tabular/' + ticket.current + '/suggest?use_ai=' + ai, 'POST', { sheets: selected })))}>
            {ai ? 'AI로 키 후보 추천' : '키 후보 찾기'}
          </Button>)}
        </div>
        {candidates && <div className="tabular-options">
          {!candidates.keys.length && !candidates.relations.length && <p>적용할 키 후보가 없습니다.</p>}
          {candidates.keys.map(key => <Button key={label(key)} variant="outline" disabled={busy}
            onClick={() => updateDraft(item => ({ ...item, primary_key: [key.column] }), key.sheet)}>기본키 적용 · {label(key)}</Button>)}
          {candidates.relations.map(link => <Button key={JSON.stringify(link)} variant="outline" disabled={busy}
            onClick={() => addRelation(link)}>외래키 추가 · {label(link)} → {label({ sheet: link.parent_sheet, column: link.parent_column })}</Button>)}
        </div>}
        {!!links.length && <ul>{links.map((link, i) => <li key={JSON.stringify(link)}>
          {label(link)} → {label({ sheet: link.parent_sheet, column: link.parent_column })}
          <Button variant="ghost" disabled={busy} onClick={() => { setLinks(links.filter((_, j) => i !== j)); setValidation(null) }}>제거</Button>
        </li>)}</ul>}
        {!destinationId && <label>새 프로젝트 이름 <input value={projectName} maxLength={80} disabled={busy}
          onChange={event => setProjectName(event.target.value)} /></label>}
      </>}
      <div className="db-toolbar">
        <Button variant="outline" disabled={busy || !selected.length} onClick={() => void run('값과 SQLite 제약조건을 검증하고 있습니다…', validate)}>가져오기 검증</Button>
      </div>
    </>}
    {validation && <section aria-label="등록 예정 데이터">
      <h3>등록 예정 데이터</h3>
      <p>{validation.row_count.toLocaleString()}행 · 테이블 {validation.table_count}개</p>
      <Errors errors={validation.errors} count={validation.error_count} />
      {validation.preview.map(item => <details key={item.table}><summary>{item.table} · 등록 예정 값</summary>
        <Preview columns={item.columns} rows={item.rows} errors={[]} /></details>)}
      <Button disabled={busy || !validation.token || (!target && !destinationId && !projectName.trim())}
        onClick={() => void run('데이터를 저장하고 있습니다…', confirm)}>{target ? '일괄 등록 확정' : destinationId ? '현재 프로젝트에 가져오기' : '새 프로젝트로 가져오기'}</Button>
    </section>}
    {status && <p role="status">{status}</p>}
    {error && <p role="alert" className="notice">{error}</p>}
  </section>
}
