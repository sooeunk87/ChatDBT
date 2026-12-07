import { useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { Button } from './ui/button'
import { scalarText, type Column, type Table } from './DesignWorkspace'

export const emptyTable = (): Table => ({
  id: crypto.randomUUID(), name: '', description: '', columns: [], primary_key: [],
  unique_keys: [], checks: [], indexes: [], foreign_keys: [],
})
const emptyColumn = (): Column => ({
  id: crypto.randomUUID(), name: '', description: '', type: 'TEXT', not_null: false, unique: false, default: null,
})
const types = ['INTEGER', 'TEXT', 'REAL', 'BLOB', 'NUMERIC']
const policies = ['NO ACTION', 'RESTRICT', 'SET NULL', 'SET DEFAULT', 'CASCADE']

export function ErdDialog({ title, children, close, wide = false }: {
  title: string; children: ReactNode; close: () => void; wide?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    const focus = document.activeElement
    dialog.showModal()
    return () => { dialog.close(); if (focus instanceof HTMLElement && focus.isConnected) focus.focus() }
  }, [])
  return <dialog ref={ref} className={'erd-dialog' + (wide ? ' erd-dialog-wide' : '')}
    aria-labelledby="erd-dialog-title" onCancel={event => { event.preventDefault(); close() }}>
    <h2 id="erd-dialog-title">{title}</h2>
    {children}
  </dialog>
}

function numericValue(raw: string) {
  const value = raw.trim()
  if (/^[+-]?[0-9]+$/.test(value)) {
    const integer = BigInt(value)
    if (integer < -9223372036854775808n || integer > 9223372036854775807n) return raw
    return Number.isSafeInteger(Number(integer)) ? Number(integer) : { integer64: String(integer) }
  }
  if (!/^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?$/i.test(value)) return raw
  const number = Number(value)
  return Number.isFinite(number) && (!Number.isInteger(number) || Number.isSafeInteger(number)) ? number : raw
}

function ColumnFields({ column, pk, change }: {
  column: Column; pk: boolean; change: (column: Column, pk: boolean) => void
}) {
  const [raw, setRaw] = useState(column.default === null ? '' : scalarText(column.default))
  const [hasDefault, setHasDefault] = useState(column.default !== null)
  function assign(patch: Partial<Column>, primary = pk) { change({ ...column, ...patch }, primary) }
  function defaultValue(value: string, type = column.type) {
    if (type === 'TEXT' || type === 'BLOB') return value
    const parsed = numericValue(value)
    return type === 'INTEGER' && typeof parsed === 'number' && !Number.isInteger(parsed) ? value : parsed
  }
  return <div className="erd-fields">
    <label>컬럼 이름<input required maxLength={128} value={column.name} onChange={e => assign({ name: e.target.value })} /></label>
    <label>데이터 타입<select value={column.type} disabled={!!column.source} onChange={e => {
      assign({ type: e.target.value, default: hasDefault ? defaultValue(raw, e.target.value) : null })
    }}>{types.map(type => <option key={type}>{type}</option>)}</select></label>
    <div className="erd-checks">
      <label><input type="checkbox" checked={pk} onChange={e => assign({}, e.target.checked)} /> PRIMARY KEY (PK)</label>
      <label><input type="checkbox" checked={column.not_null} onChange={e => assign({ not_null: e.target.checked })} /> NOT NULL</label>
      <label><input type="checkbox" checked={column.unique} onChange={e => assign({ unique: e.target.checked })} /> UNIQUE</label>
    </div>
    <label><span><input type="checkbox" checked={hasDefault} disabled={!!column.source?.default_expression} onChange={e => {
      setHasDefault(e.target.checked)
      assign({ default: e.target.checked ? defaultValue(raw) : null, explicit_default_null: false })
    }} /> DEFAULT 사용</span>
    <input aria-label="기본값 (DEFAULT)" value={raw} disabled={!hasDefault || !!column.source?.default_expression} onChange={e => {
      setRaw(e.target.value); assign({ default: defaultValue(e.target.value), explicit_default_null: false })
    }} /></label>
    <label>컬럼 설명<input maxLength={1000} value={column.description} onChange={e => assign({ description: e.target.value })} /></label>
  </div>
}

function withColumn(table: Table, column: Column, pk: boolean): Table {
  return { ...table, columns: table.columns.some(item => item.id === column.id)
    ? table.columns.map(item => item.id === column.id ? column : item) : [...table.columns, column],
    primary_key: pk ? [...new Set([...table.primary_key, column.id])] : table.primary_key.filter(id => id !== column.id) }
}

export function ColumnDialog({ table, original, close, apply }: {
  table: Table; original?: Column; close: () => void; apply: (table: Table) => void
}) {
  const [column, setColumn] = useState(original ?? emptyColumn)
  const [pk, setPk] = useState(!!original && table.primary_key.includes(original.id))
  const [error, setError] = useState('')
  return <ErdDialog title={original ? '컬럼 수정' : '컬럼 추가'} close={close}>
    <form className="erd-modal-form" onSubmit={e => {
      e.preventDefault()
      const name = column.name.trim()
      if (!name || table.columns.some(c => c.id !== column.id && c.name.toLowerCase() === name.toLowerCase())) {
        setError('비어 있거나 중복된 컬럼 이름입니다.'); return
      }
      apply(withColumn(table, { ...column, name }, pk))
    }}>
      <div className="erd-modal-body"><p className="muted">{table.name}{original && ' · ' + original.name}</p>
        <ColumnFields column={column} pk={pk} change={(next, primary) => { setColumn(next); setPk(primary) }} />
        {error && <p role="alert" className="notice">{error}</p>}
      </div>
      <div className="dialog-actions"><Button type="button" variant="outline" onClick={close}>취소</Button>
        <Button type="submit">{original ? '변경 적용' : '컬럼 추가'}</Button></div>
    </form>
  </ErdDialog>
}

export function TableDialog({ original, tables, close, apply }: {
  original?: Table; tables: Table[]; close: () => void; apply: (table: Table) => void
}) {
  const [table, setTable] = useState(original ?? emptyTable)
  const [error, setError] = useState('')
  const draftTables = original ? tables.map(t => t.id === table.id ? table : t) : [...tables, table]
  function submit(event: FormEvent) {
    event.preventDefault()
    const name = table.name.trim()
    const columns = table.columns.map(c => ({ ...c, name: c.name.trim() }))
    if (!name || tables.some(t => t.id !== table.id && t.name.toLowerCase() === name.toLowerCase()) ||
      columns.some(c => !c.name) || new Set(columns.map(c => c.name.toLowerCase())).size !== columns.length) {
      setError('테이블과 컬럼에 비어 있거나 중복된 이름이 있는지 확인해 주세요.'); return
    }
    apply({ ...table, name, columns })
  }
  return <ErdDialog title={original ? '테이블 상세 편집' : '테이블 추가'} close={close} wide>
    <form className="erd-modal-form" onSubmit={submit}>
      <div className="erd-modal-body">
        <p className="muted">최종 저장 전에 컬럼과 PRIMARY KEY를 지정하세요. 여러 컬럼을 선택하면 복합 PRIMARY KEY가 됩니다.</p>
        <div className="erd-fields">
          <label>테이블 이름<input required maxLength={128} value={table.name} onChange={e => setTable({ ...table, name: e.target.value })} /></label>
          <label>테이블 설명<input maxLength={1000} value={table.description} onChange={e => setTable({ ...table, description: e.target.value })} /></label>
        </div>
        <h3>컬럼 구성</h3>
        {table.columns.map((column, i) => <fieldset className="erd-fieldset" key={column.id}>
          <legend>{column.name || ('컬럼 ' + (i + 1))}</legend>
          <ColumnFields column={column} pk={table.primary_key.includes(column.id)}
            change={(next, pk) => setTable(withColumn(table, next, pk))} />
          {!original && <Button type="button" variant="ghost" aria-label={`컬럼 ${i + 1} 제거`}
            onClick={() => setTable({ ...table, columns: table.columns.filter(c => c.id !== column.id),
              primary_key: table.primary_key.filter(id => id !== column.id) })}><Trash2 /> 컬럼 제거</Button>}
        </fieldset>)}
        {!original && <Button type="button" variant="outline" onClick={() => setTable(withColumn(table, emptyColumn(), false))}><Plus /> 컬럼 추가</Button>}
        {original && <Constraints table={table} tables={draftTables} change={setTable} />}
        {error && <p role="alert" className="notice">{error}</p>}
      </div>
      <div className="dialog-actions"><Button type="button" variant="outline" onClick={close}>취소</Button>
        <Button type="submit">{original ? '변경 적용' : '테이블 추가'}</Button></div>
    </form>
  </ErdDialog>
}

function ColumnList({ label, table, value, change }: {
  label: string; table: Table; value: string[]; change: (ids: string[]) => void
}) {
  return <fieldset className="erd-column-list"><legend>{label}</legend>{table.columns.map(column =>
    <label key={column.id}><input type="checkbox" checked={value.includes(column.id)} onChange={e =>
      change(e.target.checked ? [...value, column.id] : value.filter(id => id !== column.id))} /> {column.name}</label>)}
    {!!value.length && <small>선택 순서 · {value.map(id => table.columns.find(c => c.id === id)?.name).join(' → ')}</small>}
  </fieldset>
}

function Constraints({ table, tables, change }: { table: Table; tables: Table[]; change: (table: Table) => void }) {
  function set<K extends 'unique_keys' | 'checks' | 'indexes' | 'foreign_keys'>(key: K, value: Table[K]) {
    change({ ...table, [key]: value })
  }
  const replace = <T,>(rows: T[], i: number, row: T) => rows.map((item, index) => index === i ? row : item)
  const remove = <T,>(rows: T[], i: number) => rows.filter((_, index) => index !== i)
  const removeButton = (label: string, action: () => void) => <Button type="button" variant="ghost" onClick={action}><Trash2 /> {label} 제거</Button>
  return <>
    <details className="erd-constraint"><summary>복합 UNIQUE · {table.unique_keys.length}개</summary>
      {table.unique_keys.map((key, i) => <div className="erd-fieldset" key={i}>
        <ColumnList label={`고유 키 ${i + 1}`} table={table} value={key} change={row => set('unique_keys', replace(table.unique_keys, i, row))} />
        {removeButton('UNIQUE', () => set('unique_keys', remove(table.unique_keys, i)))}
      </div>)}
      <Button type="button" variant="outline" onClick={() => set('unique_keys', [...table.unique_keys, []])}><Plus /> UNIQUE 추가</Button>
    </details>
    <details className="erd-constraint"><summary>CHECK · {table.checks.length}개</summary>
      {table.checks.map((check, i) => <fieldset className="erd-fieldset erd-fields" key={i}><legend>CHECK {i + 1}</legend>
        <label>대상 컬럼<select value={check.column} onChange={e => set('checks', replace(table.checks, i, { ...check, column: e.target.value }))}>
          <option value="">선택</option>{table.columns.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select></label>
        <label>비교 방식<select value={check.op} onChange={e => set('checks', replace(table.checks, i, { ...check, op: e.target.value }))}>
          {['IN', '=', '!=', '<', '<=', '>', '>='].map(op => <option key={op}>{op}</option>)}
        </select></label>
        <CheckValues values={check.values} change={values => set('checks', replace(table.checks, i, { ...check, values }))} />
        {removeButton('CHECK', () => set('checks', remove(table.checks, i)))}
      </fieldset>)}
      <Button type="button" variant="outline" onClick={() => set('checks', [...table.checks, { column: '', op: '=', values: [] }])}><Plus /> CHECK 추가</Button>
    </details>
    <details className="erd-constraint"><summary>인덱스 · {table.indexes.length}개</summary>
      {table.indexes.map((index, i) => <fieldset className="erd-fieldset erd-fields" key={i}><legend>인덱스 {i + 1}</legend>
        <label>인덱스 이름<input required value={index.name} onChange={e => set('indexes', replace(table.indexes, i, { ...index, name: e.target.value }))} /></label>
        <label><span><input type="checkbox" checked={index.unique} onChange={e => set('indexes', replace(table.indexes, i, { ...index, unique: e.target.checked }))} /> UNIQUE</span></label>
        <ColumnList label="인덱스 컬럼" table={table} value={index.columns} change={columns => set('indexes', replace(table.indexes, i, { ...index, columns }))} />
        {removeButton('인덱스', () => set('indexes', remove(table.indexes, i)))}
      </fieldset>)}
      <Button type="button" variant="outline" onClick={() => set('indexes', [...table.indexes, { name: '', columns: [], unique: false }])}><Plus /> 인덱스 추가</Button>
    </details>
    <details className="erd-constraint"><summary>FOREIGN KEY (FK) · {table.foreign_keys.length}개</summary>
      {table.foreign_keys.map((fk, i) => {
        const parent = tables.find(t => t.id === fk.target_table)
        const update = (patch: Partial<typeof fk>) => set('foreign_keys', replace(table.foreign_keys, i, { ...fk, ...patch }))
        return <fieldset className="erd-fieldset erd-fields" key={fk.id}><legend>FOREIGN KEY {i + 1}</legend>
          <ColumnList label="현재 테이블 컬럼" table={table} value={fk.columns} change={columns => update({ columns })} />
          <label>참조 테이블<select value={fk.target_table} onChange={e => update({ target_table: e.target.value, target_columns: [] })}>
            <option value="">선택</option>{tables.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label>
          {parent && <ColumnList label="참조 대상 컬럼" table={parent} value={fk.target_columns} change={target_columns => update({ target_columns })} />}
          <label>삭제 시<select value={fk.on_delete} onChange={e => update({ on_delete: e.target.value })}>{policies.map(p => <option key={p}>{p}</option>)}</select></label>
          <label>수정 시<select value={fk.on_update} onChange={e => update({ on_update: e.target.value })}>{policies.map(p => <option key={p}>{p}</option>)}</select></label>
          {removeButton('FOREIGN KEY', () => set('foreign_keys', remove(table.foreign_keys, i)))}
        </fieldset>
      })}
      <Button type="button" variant="outline" onClick={() => set('foreign_keys', [...table.foreign_keys, {
        id: crypto.randomUUID(), columns: [], target_table: '', target_columns: [], on_delete: 'NO ACTION', on_update: 'NO ACTION',
      }])}><Plus /> FOREIGN KEY 추가</Button>
    </details>
  </>
}

function CheckValues({ values, change }: { values: unknown[]; change: (values: unknown[]) => void }) {
  return <div className="erd-column-list"><strong>비교 값</strong>
    {values.map((value, i) => <CheckValue key={i + ':' + (typeof value === 'object' ? 'number' : typeof value)} value={value} index={i}
      change={next => change(values.map((old, index) => index === i ? next : old))}
      remove={() => change(values.filter((_, index) => index !== i))} />)}
    <Button type="button" variant="outline" onClick={() => change([...values, ''])}>비교 값 추가</Button>
  </div>
}

function CheckValue({ value, index, change, remove }: {
  value: unknown; index: number; change: (value: unknown) => void; remove: () => void
}) {
  const kind = typeof value === 'object' ? 'number' : typeof value
  return <div className="erd-checks">
    {kind === 'boolean' ? <label>값 {index + 1}<select value={String(value)} onChange={e => change(e.target.value === 'true')}>
      <option value="true">true</option><option value="false">false</option>
    </select></label> : <label>값 {index + 1}<input defaultValue={scalarText(value)} onChange={event => {
      const input = event.currentTarget
      const next = kind === 'number' ? numericValue(input.value) : input.value
      if (kind === 'number') input.setCustomValidity(typeof next === 'string' ? '유효한 숫자를 입력해 주세요.' : '')
    }} onBlur={event => {
      const raw = event.target.value
      const next = kind === 'number' ? numericValue(raw) : raw
      if (kind !== 'number' || typeof next !== 'string') change(next)
    }} /></label>}
    <label>값 유형<select value={kind} onChange={e => change(e.target.value === 'number' ? 0 :
      e.target.value === 'boolean' ? true : scalarText(value))}>
      <option value="string">텍스트</option><option value="number">숫자</option><option value="boolean">논리값</option>
    </select></label>
    <Button type="button" variant="ghost" onClick={remove}>값 제거</Button>
  </div>
}
