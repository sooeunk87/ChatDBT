import { useState, type FormEvent } from 'react'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import type { Design } from './DesignWorkspace'

const actions = {
  add_table: '테이블 추가', rename_table: '테이블 이름·설명', drop_table: '테이블 삭제',
  add_column: '컬럼 추가', edit_column: '컬럼 수정', drop_column: '컬럼 삭제',
  set_keys: '기본키·복합 UNIQUE', put_fk: '외래키 추가·수정', drop_fk: '외래키 삭제',
}
type Action = keyof typeof actions
type Operation = { op: Action; [field: string]: unknown }
type Outcome = { request_id: string; status: 'confirmation' | 'applied' | 'cancelled'; changes: string[]; risks: string[] }
const sqlTypes = ['INTEGER', 'TEXT', 'REAL', 'BLOB', 'NUMERIC']
const fkActions = ['NO ACTION', 'RESTRICT', 'SET NULL', 'SET DEFAULT', 'CASCADE']
const split = (text: string) => text.split(',').map(t => t.trim()).filter(Boolean)

export function DesignEditForm({ design, tableId, projectId, onChanged }: {
  design: Design; tableId: string | null; projectId: string; onChanged: () => Promise<void>
}) {
  const [action, setAction] = useState<Action>(tableId ? 'edit_column' : 'add_table')
  const [targetTable, setTargetTable] = useState(tableId ?? design.tables[0]?.id ?? '')
  const [targetColumn, setTargetColumn] = useState('')
  const [queue, setQueue] = useState<Operation[]>([])
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState<string | null>(null)
  const previous = design.tables.find(item => item.id === targetTable)
  const selectedColumn = previous?.columns.find(col => col.id === targetColumn)
  const pendingNames = queue.filter(item => item.op === 'add_table').map(item => String(item.name))
  const editPath = '/projects/' + projectId + '/design/edits'

  function enqueue(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const get = (name: string) => String(fields.get(name) ?? '').trim()
    const fieldText = (name: string) => String(fields.get(name) ?? '')
    try {
      let operation: Operation = { op: action, table: targetTable }
      if (action === 'add_table') operation = { op: action, name: get('name'), description: fieldText('description') }
      if (action === 'rename_table') Object.assign(operation, { name: get('name'), description: fieldText('description') })
      if (action === 'add_column' || action === 'edit_column') {
        const raw = fieldText('default')
        const type = get('type')
        let value: string | number | boolean | null = null
        if (fields.has('has_default')) {
          if (type === 'TEXT') value = raw
          else if (type === 'BLOB' || !raw.trim() || !Number.isFinite(Number(raw)) ||
            (type === 'INTEGER' && !Number.isSafeInteger(Number(raw)))) throw new Error('기본값이 컬럼 자료형에 맞지 않습니다.')
          else value = Number(raw)
        }
        operation.column = {
          name: get('name'), description: fieldText('description'), type,
          not_null: fields.has('not_null'), unique: fields.has('unique'), default: value,
        }
        if (action === 'edit_column') {
          if (!selectedColumn) throw new Error('수정할 컬럼을 선택해 주세요.')
          operation.target = selectedColumn.id
          operation.clear_default = !fields.has('has_default') && selectedColumn.default !== null
        }
      }
      if (action === 'drop_column') {
        if (!selectedColumn) throw new Error('삭제할 컬럼을 선택해 주세요.')
        operation.target = selectedColumn.id
      }
      if (action === 'set_keys') {
        operation.primary_key = split(get('primary_key'))
        operation.unique_keys = get('unique_keys').split(';').map(split).filter(group => group.length)
      }
      if (action === 'put_fk') {
        operation.target = get('foreign_id') || null
        operation.foreign_key = {
          columns: split(get('columns')), target_table: get('target_table'), target_columns: split(get('target_columns')),
          on_delete: get('on_delete'), on_update: get('on_update'),
        }
      }
      if (action === 'drop_fk') operation.target = get('foreign_id')
      setQueue(items => [...items, operation]); setAttempt(null); setError(''); setOutcome(null)
      if (action === 'add_table') { setTargetTable(String(operation.name)); setTargetColumn(''); setAction('add_column') }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '작업을 추가할 수 없습니다.')
    }
  }

  async function submit(approve?: boolean) {
    if (busy) return
    setBusy(true); setError('')
    try {
      let result: Outcome
      if (approve === undefined) {
        const request_id = attempt ?? crypto.randomUUID()
        setAttempt(request_id)
        result = await api<Outcome>(editPath, 'POST', { request_id, version: design.version, operations: queue })
      } else {
        result = await api<Outcome>(editPath + '/' + outcome!.request_id, 'POST', { approve })
      }
      setOutcome(result)
      if (result.status !== 'confirmation') {
        setQueue([]); setAttempt(null)
        if (result.status === 'applied') await onChanged()
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '설계 변경에 실패했습니다.')
    } finally { setBusy(false) }
  }

  const columnAction = action === 'edit_column' || action === 'drop_column'
  const namesFrom = (ids: string[]) => ids.map(id => previous?.columns.find(col => col.id === id)?.name ?? id).join(', ')
  const fkControls = action === 'put_fk' || action === 'drop_fk'
  return <details className="db-editor design-edit-form">
    <summary>직접 설계 편집</summary>
    {error && <p role="alert" className="notice">{error}</p>}
    {outcome && <p role="status">{{
      applied: '설계 변경을 저장했습니다.', cancelled: '설계 변경을 취소했습니다.', confirmation: '아래 변경을 확인해 주세요.',
    }[outcome.status]}</p>}
    {outcome?.status === 'confirmation' ? <>
      <ul>{outcome.changes.map((change, index) => <li key={index}>{change}</li>)}</ul>
      <ul>{outcome.risks.map((risk, index) => <li key={index}>{risk}</li>)}</ul>
      <div className="db-toolbar">
        <Button variant="outline" disabled={busy} onClick={() => void submit(false)}>취소</Button>
        <Button variant="destructive" disabled={busy} onClick={() => void submit(true)}>파괴적 변경 적용</Button>
      </div>
    </> : <>
      <form className="design-fields" onSubmit={enqueue} key={action + targetTable + targetColumn}>
        <label>작업 종류<select value={action} onChange={event => setAction(event.target.value as Action)}>
          {Object.entries(actions).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></label>
        {action !== 'add_table' && <label>대상 테이블<select required value={targetTable} onChange={event => {
          setTargetTable(event.target.value); setTargetColumn('')
        }}><option value="">선택</option>{design.tables.map(table => <option value={table.id} key={table.id}>{table.name}</option>)}
          {pendingNames.map(table => <option value={table} key={table}>{table} (추가 예정)</option>)}</select></label>}
        {columnAction && <label>대상 컬럼<select required value={targetColumn} onChange={event => setTargetColumn(event.target.value)}>
          <option value="">선택</option>{previous?.columns.map(col => <option value={col.id} key={col.id}>{col.name}</option>)}
        </select></label>}
        {['add_table', 'rename_table', 'add_column', 'edit_column'].includes(action) && <>
          <label>이름<input name="name" required defaultValue={action === 'rename_table' ? previous?.name :
            action === 'edit_column' ? selectedColumn?.name : undefined} /></label>
          <label>설명<input name="description" defaultValue={action === 'rename_table' ? previous?.description :
            action === 'edit_column' ? selectedColumn?.description : undefined} /></label>
        </>}
        {(action === 'add_column' || action === 'edit_column') && <>
          <label>자료형<select name="type" defaultValue={action === 'edit_column' ? selectedColumn?.type : 'TEXT'}>
            {sqlTypes.map(type => <option key={type}>{type}</option>)}</select></label>
          <div className="db-toolbar">
            <label><input type="checkbox" name="not_null" defaultChecked={action === 'edit_column' && selectedColumn?.not_null} /> NOT NULL</label>
            <label><input type="checkbox" name="unique" defaultChecked={action === 'edit_column' && selectedColumn?.unique} /> UNIQUE</label>
            <label><input type="checkbox" name="has_default" defaultChecked={action === 'edit_column' && selectedColumn?.default != null} /> 기본값 사용</label>
          </div>
          <label>기본값<input name="default" defaultValue={action === 'edit_column' && selectedColumn?.default != null ? String(selectedColumn.default) : ''} /></label>
        </>}
        {action === 'set_keys' && <>
          <label>기본키 컬럼 (쉼표 구분)<input required name="primary_key" defaultValue={namesFrom(previous?.primary_key ?? [])} /></label>
          <label>복합 UNIQUE (컬럼은 쉼표, 제약별 세미콜론)
            <input name="unique_keys" defaultValue={previous?.unique_keys.map(namesFrom).join('; ')} /></label>
        </>}
        {fkControls && <label>외래키<select name="foreign_id" required={action === 'drop_fk'}>
          <option value="">{action === 'put_fk' ? '새 외래키' : '선택'}</option>
          {previous?.foreign_keys.map(key => <option key={key.id} value={key.id}>{namesFrom(key.columns)}</option>)}
        </select></label>}
        {action === 'put_fk' && <>
          <label>참조하는 컬럼 (쉼표 구분)<input name="columns" required /></label>
          <label>참조 대상 테이블<select name="target_table" required>
            {design.tables.map(table => <option key={table.id} value={table.id}>{table.name}</option>)}
            {pendingNames.map(table => <option key={table}>{table}</option>)}
          </select></label>
          <label>참조 대상 컬럼 (쉼표 구분)<input name="target_columns" required /></label>
          <label>ON DELETE<select name="on_delete">{fkActions.map(value => <option key={value}>{value}</option>)}</select></label>
          <label>ON UPDATE<select name="on_update">{fkActions.map(value => <option key={value}>{value}</option>)}</select></label>
        </>}
        <Button type="submit" variant="outline" disabled={busy || queue.length >= 80}>작업 목록에 추가</Button>
      </form>
      {!!queue.length && <>
        <ol>{queue.map((item, index) => <li key={index}>
          {actions[item.op]} · {design.tables.find(table => table.id === item.table)?.name ?? String(item.table ?? item.name)}
          {item.column && typeof item.column === 'object' && 'name' in item.column ? ' · ' + String(item.column.name) : ''}
          <Button variant="ghost" disabled={busy} aria-label={`작업 ${index + 1} 제거`} onClick={() => {
            setAttempt(null); setQueue(rows => rows.filter((_, i) => i !== index))
          }}>제거</Button>
        </li>)}</ol>
        <Button disabled={busy} onClick={() => void submit()}>설계 변경 검증 및 저장</Button>
      </>}
    </>}
  </details>
}
