import { useState } from 'react'
import { Button } from './ui/button'
import { ErdDialog } from './ErdDialogs'

const limit = 100 // ProjectData.MAX_BATCH
const presets = [5, 10, 20, 50, 100]

export function DummyDataDialog({ tables, initialTable, close, generate }: {
  tables: string[]; initialTable: string; close: () => void
  generate: (table: string, count: number, conditions: string) => void
}) {
  const [table, setTable] = useState(initialTable)
  const [count, setCount] = useState('10')
  const [conditions, setConditions] = useState('')
  const rows = Number(count)
  const valid = tables.includes(table) && Number.isInteger(rows) && rows >= 1 && rows <= limit
  return <ErdDialog title="더미 데이터 생성" close={close}>
    <form className="erd-modal-form" onSubmit={event => {
      event.preventDefault()
      if (valid) generate(table, rows, conditions.trim())
    }}>
      <div className="erd-modal-body dummy-data-fields">
        <label>대상 테이블<select value={table} onChange={event => setTable(event.target.value)}>
          {tables.map(name => <option key={name}>{name}</option>)}
        </select></label>
        <label>생성할 레코드 수<input type="number" inputMode="numeric" min={1} max={limit} step={1}
          required value={count} onChange={event => setCount(event.target.value)} /></label>
        <div className="db-toolbar" aria-label="레코드 수 빠른 선택">
          {presets.map(size => <Button key={size} variant="outline" aria-pressed={rows === size}
            onClick={() => setCount(String(size))}>{size}개</Button>)}
        </div>
        <label>추가 조건 (선택)<textarea rows={3} maxLength={2000} value={conditions}
          onChange={event => setConditions(event.target.value)} /></label>
        <p className="muted">최대 {limit}행을 요청할 수 있습니다. 생성 결과는 DBT Assistant에서 확인하고 적용할 수 있어요.</p>
      </div>
      <div className="dialog-actions">
        <Button variant="outline" onClick={close}>취소</Button>
        <Button type="submit" disabled={!valid}>생성하기</Button>
      </div>
    </form>
  </ErdDialog>
}
