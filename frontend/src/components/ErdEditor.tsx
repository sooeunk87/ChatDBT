import { useRef, useState } from 'react'
import { Pencil, Plus } from 'lucide-react'
import { api } from '@/lib/api'
import { Button } from './ui/button'
import { Diagram, scalarText, TableDetails, type Column, type Design, type ErdAction, type Table } from './DesignWorkspace'
import { ColumnDialog, ErdDialog, TableDialog } from './ErdDialogs'
import './erd-editor.css'

type Counts = { added: number; modified: number; deleted: number }
type Outcome = { request_id: string; status: 'confirmation' | 'applied' | 'cancelled'; risks: string[]; counts: Counts; design?: Design }
type EditorModal =
  | { kind: 'table'; table?: Table }
  | { kind: 'column' | 'delete'; table: Table; column?: Column }
  | { kind: 'inspect'; table: Table }
  | { kind: 'cancel' }
const kinds = ['primary_key', 'unique_keys', 'checks', 'foreign_keys', 'indexes'] as const
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
const affected = (key: Table['foreign_keys'][number], target: Table, owner: Table, column?: Column) =>
  key.target_table === target.id && (!column || key.target_columns.includes(column.id)) ||
  owner.id === target.id && (!column || key.columns.includes(column.id))

function changeCount(base: Table[], tables: Table[]) {
  let count = tables.filter(t => !base.some(old => old.id === t.id)).length
  for (const old of base) {
    const next = tables.find(t => t.id === old.id)
    if (!next) { count++; continue }
    if (old.name !== next.name || old.description !== next.description) count++
    count += kinds.filter(key => !same(old[key], next[key])).length
    count += old.columns.filter(c => !same(c, next.columns.find(col => col.id === c.id))).length
    count += next.columns.filter(c => !old.columns.some(col => col.id === c.id)).length
  }
  return count
}

function deletion(tables: Table[], target: Table, column?: Column) {
  const impacts: string[] = []
  const kept = tables.filter(table => column || table.id !== target.id).map(table => {
    const foreign_keys = table.foreign_keys.filter(key => {
      if (!affected(key, target, table, column)) return true
      const names = key.columns.map(id => table.columns.find(c => c.id === id)?.name ?? id)
      impacts.push(`외래키 — ${table.name} (${names.join(', ')})`)
      return false
    })
    if (!column || table.id !== target.id) return { ...table, foreign_keys }
    const id = column.id
    const names = (ids: string[]) => ids.map(key => table.columns.find(c => c.id === key)?.name ?? key).join(', ')
    if (table.primary_key.includes(id)) impacts.push('기본키 — ' + names(table.primary_key))
    const unique_keys = table.unique_keys.filter(key => {
      if (!key.includes(id)) return true
      impacts.push('UNIQUE — ' + names(key)); return false
    })
    const checks = table.checks.filter(check => {
      if (check.column !== id) return true
      impacts.push('CHECK — ' + column.name + ' ' + check.op + ' ' + check.values.map(scalarText).join(', ')); return false
    })
    const indexes = table.indexes.filter(index => {
      if (!index.columns.includes(id)) return true
      impacts.push('인덱스 — ' + index.name); return false
    })
    if (column.unique) impacts.push('컬럼 UNIQUE — ' + column.name)
    return { ...table, foreign_keys, unique_keys, checks, indexes,
      primary_key: table.primary_key.includes(id) ? [] : table.primary_key, columns: table.columns.filter(c => c.id !== id) }
  })
  if (!column) {
    if (target.primary_key.length) impacts.push(`기본키 — ${target.name}`)
    target.unique_keys.forEach(key => impacts.push('UNIQUE — ' + key.map(id => target.columns.find(c => c.id === id)?.name).join(', ')))
    target.checks.forEach(check => impacts.push('CHECK — ' + target.columns.find(c => c.id === check.column)?.name + ' ' + check.op))
    target.indexes.forEach(index => impacts.push('인덱스 — ' + index.name))
    target.foreign_keys.forEach(key => impacts.push('외래키 — ' + key.columns.map(id => target.columns.find(c => c.id === id)?.name).join(', ')))
  }
  return { kept, impacts: [...new Set(impacts)] }
}

export function ErdEditor({ design, projectId, tableId, select, blocked, databaseState, onDirty, onSaved, onImport }: {
  design: Design; projectId: string; tableId: string | null; select: (id: string | null) => void;
  blocked: boolean; databaseState: string | null; onDirty: (dirty: boolean) => void;
  onSaved: (design: Design, message: string) => void
  onImport: () => void
}) {
  const [session, setSession] = useState<{ base: Design; tables: Table[] } | null>(null)
  const [modal, setModal] = useState<EditorModal | null>(null)
  const [result, setResult] = useState<Outcome | null>(null)
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const attempt = useRef<string | null>(null)
  const [error, setError] = useState('')
  const tables = session?.tables ?? design.tables
  const count = session ? changeCount(session.base.tables, tables) : 0
  const incomplete = session && tables.find(table => !table.columns.length || !table.imported && !table.primary_key.length)
  const chosen = tables.find(table => table.id === tableId)
  const stale = !!session && session.base.version !== design.version
  const close = () => setModal(null)
  const path = '/projects/' + projectId + '/design/edits'

  function update(next: Table[]) {
    if (!session) return
    setSession({ ...session, tables: next })
    onDirty(changeCount(session.base.tables, next) > 0)
    attempt.current = null
    setError('')
    close()
  }

  function apply(table: Table) {
    update(tables.some(item => item.id === table.id) ? tables.map(t => t.id === table.id ? table : t) : [...tables, table])
    select(table.id)
  }

  function stop() {
    if (tableId && !design.tables.some(table => table.id === tableId)) select(null)
    setSession(null); onDirty(false); attempt.current = null; setError(''); close()
  }

  const action: ErdAction = (kind, table, column) => {
    if (lock.current) return
    select(table.id)
    setModal(kind === 'table' ? { kind, table } : { kind, table, column })
  }

  async function save(decision?: boolean) {
    if (!session || lock.current || (decision !== false && (blocked || stale || !!incomplete || !count))) return
    lock.current = true
    setBusy(true); setError('')
    try {
      const outcome = decision === undefined ? await api<Outcome>(path, 'POST', {
        request_id: attempt.current ??= crypto.randomUUID(), version: session.base.version, draft: { tables },
      }) : await api<Outcome>(path + '/' + result!.request_id, 'POST', { approve: decision })
      if (outcome.status === 'confirmation') setResult(outcome)
      if (outcome.status === 'cancelled') { setResult(null); attempt.current = null }
      if (outcome.status === 'applied' && outcome.design) {
        const { added, modified, deleted } = outcome.counts
        stop(); setResult(null)
        onSaved(outcome.design, `설계 변경 사항이 저장되었습니다. 추가 ${added}건 · 수정 ${modified}건 · 삭제 ${deleted}건`)
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '설계 저장에 실패했습니다.')
    } finally { lock.current = false; setBusy(false) }
  }

  const removal = modal?.kind === 'delete' ? deletion(tables, modal.table, modal.column) : null
  return <div className="design-editor">
    <Diagram projectId={projectId} tables={tables} tableId={tableId} onSelect={select} action={session ? action : undefined}
      onImport={!design.tables.length && databaseState === 'unbuilt' ? onImport : undefined} tools={session ? <>
      <strong>편집 모드</strong>
      <Button variant="outline" disabled={busy} onClick={() => setModal({ kind: 'table' })}><Plus /> 테이블 추가</Button>
      <span className="muted" aria-live="polite">변경 {count}건</span>
      <Button variant="outline" disabled={busy} onClick={() => count ? setModal({ kind: 'cancel' }) : stop()}>취소</Button>
      <Button disabled={!count || busy || !!incomplete || stale || blocked} onClick={() => void save()}>{busy ? '저장 중…' : '저장'}</Button>
    </> : <>
      <Button variant="outline" disabled={blocked} onClick={() => setSession({ base: design, tables: design.tables })}><Pencil /> 편집</Button>
      {chosen && <Button variant="outline" onClick={() => setModal({ kind: 'inspect', table: chosen })}>테이블 정보</Button>}
    </>} />
    {(error || incomplete || stale || blocked) && !result && <div className="erd-editor-notices">
      {error && <p role="alert" className="notice">{error}</p>}
      {incomplete && <p role="status" className="notice">{incomplete.name} · {incomplete.columns.length ? '기본키를 지정하세요.' : '컬럼과 기본키를 추가하세요.'}</p>}
      {stale && <p role="alert" className="notice">다른 작업이 설계를 변경했습니다. 편집을 취소한 뒤 최신 설계를 확인하세요.</p>}
      {blocked && <p role="status" className="notice">진행 중인 AI 요청 또는 변경 제안을 먼저 처리하세요.</p>}
    </div>}
    {modal?.kind === 'table' && <TableDialog original={modal.table} tables={tables} close={close} apply={apply} />}
    {modal?.kind === 'column' && <ColumnDialog table={modal.table} original={modal.column} close={close} apply={apply} />}
    {modal?.kind === 'inspect' && <ErdDialog title={modal.table.name + ' · 컬럼 및 제약조건'} close={close} wide>
      <div className="erd-modal-body"><TableDetails table={modal.table} tables={tables} /></div>
      <div className="dialog-actions"><Button variant="outline" onClick={close}>닫기</Button></div>
    </ErdDialog>}
    {modal?.kind === 'delete' && removal && <ErdDialog title={modal.column ? '컬럼을 삭제할까요?' : '테이블을 삭제할까요?'} close={close}>
      <div className="erd-modal-body">
        <p>{modal.column ? `${modal.table.name} 테이블의 ${modal.column.name} 컬럼` : modal.table.name + ' 테이블'}을 삭제합니다.</p>
        {!!removal.impacts.length && <><p>함께 제거되는 제약조건과 인덱스</p><ul>{removal.impacts.map(impact => <li key={impact}>{impact}</li>)}</ul></>}
        <p className="muted">변경 사항은 최종 저장 시 반영됩니다.</p>
        {modal.column && modal.table.autoincrement && modal.table.primary_key.includes(modal.column.id) &&
          <p role="alert" className="notice">AUTOINCREMENT가 사용하는 기본키 컬럼은 삭제할 수 없습니다.</p>}
      </div>
      <div className="dialog-actions"><Button variant="outline" onClick={close}>취소</Button>
        <Button variant="destructive" disabled={!!modal.column && !!modal.table.autoincrement && modal.table.primary_key.includes(modal.column.id)}
          onClick={() => { if (!modal.column) select(null); update(removal.kept) }}>삭제</Button></div>
    </ErdDialog>}
    {modal?.kind === 'cancel' && <ErdDialog title="편집을 취소할까요?" close={close}>
      <p className="erd-modal-body">저장하지 않은 변경 사항이 사라집니다.</p>
      <div className="dialog-actions"><Button variant="outline" onClick={close}>계속 편집</Button>
        <Button variant="destructive" onClick={stop}>편집 취소</Button></div>
    </ErdDialog>}
    {result && <ErdDialog title="변경 사항을 저장할까요?" close={() => { void save(false) }}>
      <div className="erd-modal-body">
        <ul>{result.risks.map(risk => <li key={risk}>{risk}</li>)}</ul>
        <p className="muted">추가 확인이 필요한 변경 사항만 표시됩니다.</p>
        <p className="muted">{databaseState === 'built' || databaseState === 'outdated'
          ? '설계를 저장한 뒤 데이터 탭에서 실제 DB 반영과 데이터 영향을 별도로 검토할 수 있습니다.'
          : '설계만 저장합니다. 실제 SQLite 데이터베이스 구축은 데이터 탭에서 진행할 수 있습니다.'}</p>
        {error && <p role="alert" className="notice">{error}</p>}
      </div>
      <div className="dialog-actions"><Button variant="outline" disabled={busy} onClick={() => void save(false)}>계속 편집</Button>
        <Button disabled={busy || blocked || stale} onClick={() => void save(true)}>{busy ? '처리 중…' : '변경 사항 저장'}</Button></div>
    </ErdDialog>}
  </div>
}
