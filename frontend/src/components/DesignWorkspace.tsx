import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Background, Controls, Handle, Position, ReactFlow, useNodesState, useUpdateNodeInternals, type Edge, type Node, type NodeProps,
  type ReactFlowInstance, type Viewport, type XYPosition } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { Copy, Download, LayoutGrid, Pencil, Plus, Table2, Trash2, Upload } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { api, type SqlDialect } from "@/lib/api"
import { SqlEditor } from './SqlEditor'

type NativeColumn = { length?: number | null; precision?: number | null; scale?: number | null; unsigned?: boolean; auto_increment?: boolean; current_timestamp?: boolean }

export type Integer64 = { integer64: string }
export type Column = { explicit_default_null?: boolean; native?: NativeColumn | null; source?: NativeColumn & { type: string; charset?: string; collation?: string; choices?: string[]; default_expression?: string; on_update_current_timestamp?: boolean; generated_if_null?: string[] }; id: string; name: string; description: string; type: string; not_null: boolean; unique: boolean; default: string | number | boolean | Integer64 | null }
export const scalarText = (value: unknown) => value && typeof value === 'object' && 'integer64' in value ? String(value.integer64) : String(value)
type ForeignKey = { id: string; columns: string[]; target_table: string; target_columns: string[]; on_delete: string; on_update: string }
export type Table = { imported_checks?: unknown[][]; imported?: boolean; autoincrement?: boolean; source_charset?: string; source_collation?: string;
  id: string; name: string; description: string; columns: Column[]
  primary_key: string[]; unique_keys: string[][]; foreign_keys: ForeignKey[]
  indexes: { name: string; columns: string[]; unique: boolean }[]
  checks: { column: string; op: string; values: unknown[] }[]
}
export type Design = { version: number; tables: Table[]; sql: string }
export type ErdAction = (kind: 'table' | 'column' | 'delete', table: Table, column?: Column) => void
type TableNode = Node<{ table: Table; width: number; linked: Set<string>; entering?: boolean; action?: ErdAction }, 'table'>
type LayoutPreference = { positions: Map<string, XYPosition>; viewport?: Viewport }
const layouts = new Map<string, LayoutPreference>()

function typeLabel(column: Column) {
  const n = column.source ?? column.native
  const type = column.source?.type ?? column.type
  const size = type === 'VARCHAR' || type === 'CHAR' ? '(' + n?.length + ')' :
    type === 'DECIMAL' ? '(' + n?.precision + ',' + n?.scale + ')' : ''
  return type + size + (n?.unsigned ? ' UNSIGNED' : '')
}

function flags(table: Table, column: Column) {
  return [table.primary_key.includes(column.id) && 'PK',
    table.foreign_keys.some(key => key.columns.includes(column.id)) && 'FK',
    (column.unique || table.unique_keys.some(key => key.length === 1 && key[0] === column.id)) && 'UQ',
    (column.not_null || table.primary_key.includes(column.id)) && 'NN'].filter(flag => flag !== false)
}

function tableWidth(table: Table) {
  const header = table.name.length * 8 + 64
  const rows = table.columns.map(column =>
    column.name.length * 7.4 + Math.max(48, Math.min(17, typeLabel(column).length) * 7) + flags(table, column).length * 25 + 38)
  return Math.min(336, Math.ceil(Math.max(192, header, ...rows)))
}

function TableNodeView({ id, data }: NodeProps<TableNode>) {
  const table = data.table
  const updateNode = useUpdateNodeInternals()
  useEffect(() => updateNode(id), [id, table.columns, data.width, updateNode])
  return <div className={`erd-table${data.entering ? ' erd-enter' : ''}`} style={{ width: data.width }}>
    <header><span className="erd-table-icon"><Table2 size={13} /></span><strong title={table.name}>{table.name}</strong><small>{table.columns.length}</small>
      {data.action && <div className="erd-node-actions nodrag nopan" onClick={event => event.stopPropagation()}>
        <Button variant="ghost" size="icon" aria-label={table.name + ' 테이블 편집'} title="테이블 편집" onClick={() => data.action?.('table', table)}><Pencil /></Button>
        <Button variant="ghost" size="icon" aria-label={table.name + ' 테이블 삭제'} title="테이블 삭제" onClick={() => data.action?.('delete', table)}><Trash2 /></Button>
      </div>}
    </header>
    <ul>{table.columns.map(column => <li key={column.id} className={data.linked.has(column.id) ? 'erd-linked' : undefined}>
      <Handle type="target" id={column.id + '-left'} position={Position.Left} isConnectable={false} />
      <Handle type="source" id={column.id + '-left'} position={Position.Left} isConnectable={false} />
      <span title={column.name} className="erd-column">{column.name}</span>
      <span className="erd-flags">{flags(table, column).map(flag => <small key={flag} data-flag={flag} title={{
        PK: '기본키', FK: '외래키', UQ: '고유값', NN: 'NOT NULL',
      }[flag]}>{flag}</small>)}</span><div className="erd-column-type"><code title={typeLabel(column)}>{typeLabel(column)}</code>
      {data.action && <div className="erd-column-actions nodrag nopan" onClick={event => event.stopPropagation()}>
        <Button variant="ghost" size="icon" aria-label={column.name + ' 컬럼 수정'} title="컬럼 수정" onClick={() => data.action?.('column', table, column)}><Pencil /></Button>
        <Button variant="ghost" size="icon" aria-label={column.name + ' 컬럼 삭제'} title="컬럼 삭제" onClick={() => data.action?.('delete', table, column)}><Trash2 /></Button>
      </div>}</div>
      <Handle type="target" id={column.id + '-right'} position={Position.Right} isConnectable={false} />
      <Handle type="source" id={column.id + '-right'} position={Position.Right} isConnectable={false} />
    </li>)}</ul>
    {!table.columns.length && <p className="erd-empty-columns">아직 컬럼이 없습니다.</p>}
    {data.action && <div className="erd-node-footer nodrag nopan" onClick={event => event.stopPropagation()}>
      <Button variant="ghost" aria-label={table.name + ' 컬럼 추가'} onClick={() => data.action?.('column', table)}><Plus /> 컬럼 추가</Button>
    </div>}
  </div>
}
const nodeTypes = { table: TableNodeView }

function graph(tables: Table[], viewport = { width: 1000, height: 650 },
  measurements = new Map<string, number>()) {
  const byId = new Map(tables.map(table => [table.id, table]))
  const linked = new Map(tables.map(table => [table.id, new Set<string>()]))
  const adjacency = new Map(tables.map(table => [table.id, new Set<string>()]))
  for (const table of tables) {
    for (const key of table.foreign_keys) {
      key.columns.forEach(column => linked.get(table.id)?.add(column))
      key.target_columns.forEach(column => linked.get(key.target_table)?.add(column))
      if (key.target_table !== table.id && byId.has(key.target_table)) {
        adjacency.get(table.id)!.add(key.target_table)
        adjacency.get(key.target_table)!.add(table.id)
      }
    }
  }
  const degree = (table: Table) => adjacency.get(table.id)!.size
  const remaining = [...tables].sort((a, b) => degree(b) - degree(a))
  const connected: Table[] = []
  while (remaining.length) {
    const pivot = connected.at(-1)
    const i = pivot ? remaining.findIndex(item => adjacency.get(pivot.id)!.has(item.id)) : -1
    connected.push(remaining.splice(Math.max(0, i), 1)[0])
  }
  const pairs = [...adjacency].flatMap(([id, neighbors]) => [...neighbors].filter(target => id < target)
    .map(target => [id, target] as const))
  const crossingPairs = pairs.slice(0, 90)
  const side = (a: XYPosition, b: XYPosition, c: XYPosition) => (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)
  const heights = new Map(tables.map(table => [table.id,
    Math.max(86 + table.columns.length * 34, measurements.get(table.id) ?? 0)]))
  const widths = new Map(tables.map(table => [table.id, tableWidth(table)]))
  let nodes: TableNode[] = []
  let best = -Infinity
  const { width: areaWidth, height: areaHeight } = viewport
  for (const ordering of [connected, tables]) {
    for (let columns = 1; columns <= Math.min(10, ordering.length); columns++) {
      const columnWidths = Array.from({ length: columns }, (_, c) =>
        Math.max(...ordering.filter((_, index) => index % columns === c).map(table => widths.get(table.id)!)))
      const positioned: TableNode[] = []
      let y = 0
      for (let start = 0; start < ordering.length; start += columns) {
        const row = ordering.slice(start, start + columns)
        let x = 0
        for (const [column, table] of row.entries()) {
          positioned.push({ id: table.id, type: 'table', position: { x, y },
            data: { table, width: widths.get(table.id)!, linked: linked.get(table.id)! } })
          x += columnWidths[column] + 76
        }
        y += Math.max(...row.map(table => heights.get(table.id)!)) + 42
      }
      const w = columnWidths.reduce((sum, width) => sum + width, 0) + (columns - 1) * 76
      const h = y - 42
      const centers = new Map(positioned.map(({ id, position }) => [id,
        { x: position.x + widths.get(id)! / 2, y: position.y + heights.get(id)! / 2 }]))
      const segments = crossingPairs.map(([from, to]) => [centers.get(from)!, centers.get(to)!] as const)
      let crossings = 0
      for (const [index, [a, b]] of segments.entries()) {
        for (const [c, d] of segments.slice(index + 1)) {
          if (side(a, b, c) * side(a, b, d) < 0 && side(c, d, a) * side(c, d, b) < 0) crossings++
        }
      }
      const length = pairs.reduce((sum, [id, target]) => {
        const a = centers.get(id)!, b = centers.get(target)!
        return sum + Math.hypot(a.x - b.x, a.y - b.y)
      }, 0)
      const fit = Math.min(1.2, areaWidth / (w * 1.4), areaHeight / (h * 1.4))
      const aspectDifference = Math.abs(Math.log((w / h) / (areaWidth / areaHeight)))
      const score = Math.log(fit) - .18 * aspectDifference - (pairs.length ? .18 * length / pairs.length / Math.hypot(w, h) : 0)
        - .14 * crossings / Math.max(1, segments.length ** 2 / 2)
      if (score > best) { nodes = positioned; best = score }
    }
  }
  const edges: Edge[] = tables.flatMap(table => table.foreign_keys.flatMap(key => key.columns.flatMap((id, index) => {
    if (!table.columns.some(column => column.id === id) ||
      !tables.find(item => item.id === key.target_table)?.columns.some(column => column.id === key.target_columns[index])) return []
    return [{
    id: `${key.id}:${id}:${key.target_columns[index]}`, source: table.id, target: key.target_table, type: 'smoothstep',
    sourceHandle: id, targetHandle: key.target_columns[index],
    ariaLabel: `${table.name}.${table.columns.find(col => col.id === id)?.name} → ${tables.find(item => item.id === key.target_table)?.name}.${
      tables.find(item => item.id === key.target_table)?.columns.find(col => col.id === key.target_columns[index])?.name}`,
  }]
  })))
  return { nodes, edges }
}

export function Diagram({ tables, onSelect, projectId, tableId, action, tools, onImport }: {
  tables: Table[]; onSelect: (id: string) => void; projectId: string; tableId: string | null;
  action?: ErdAction; tools: ReactNode; onImport?: () => void
}) {
  const [preference] = useState(() => {
    const cached = layouts.get(projectId)
    if (cached) return cached
    const next: LayoutPreference = { positions: new Map() }
    layouts.set(projectId, next)
    return next
  })
  const newLayout = useRef(!preference.viewport && !preference.positions.size)
  const editing = !!action
  const bounds = useRef<HTMLDivElement>(null)
  const viewSize = () => ({ width: bounds.current?.clientWidth || 1000, height: bounds.current?.clientHeight || 650 })
  const [layout] = useState(() => graph(tables))
  const [nodes, setNodes, onNodesChange] = useNodesState(layout.nodes.map(node => ({
    ...node, position: preference.positions.get(node.id) ?? node.position,
  })))
  const [edges, setEdges] = useState(layout.edges)
  const previousIds = useRef(new Set(tables.map(table => table.id)))
  const flow = useRef<ReactFlowInstance<TableNode, Edge> | null>(null)

  useEffect(() => {
    const next = graph(tables, viewSize())
    const ids = new Set(tables.map(table => table.id))
    const newId = tables.find(table => !previousIds.current.has(table.id))?.id
    previousIds.current = ids
    if (newId) requestAnimationFrame(() => { void flow.current?.fitView({ padding: .2, maxZoom: 1.2 }) })
    setNodes(current => {
      const byId = new Map(current.map(node => [node.id, node]))
      const result = next.nodes.map(node => {
        const old = byId.get(node.id)
        return { ...old, ...node, position: old?.position ?? preference.positions.get(node.id) ?? node.position,
          measured: old?.measured, data: { ...node.data, entering: !old } }
      })
      return result
    })
    setEdges(current => {
      const existing = new Set(current.map(edge => edge.id))
      return next.edges.map(edge => ({ ...edge, className: existing.has(edge.id) ? '' : 'erd-edge-enter' }))
    })
  }, [tables, preference, setNodes])

  const related = new Set(edges.flatMap(edge => edge.source === tableId || edge.target === tableId ? [edge.source, edge.target] : []))
  const shownNodes = nodes.map(node => ({ ...node, data: { ...node.data, action }, selected: node.id === tableId,
    className: node.id === tableId ? 'erd-selected' : related.has(node.id) ? 'erd-related' : '' }))
  const byId = new Map(nodes.map(node => [node.id, node.position]))
  const shownEdges = edges.map(edge => {
    const from = byId.get(edge.source)?.x ?? 0
    const to = byId.get(edge.target)?.x ?? 0
    const sourceSide = from > to ? 'left' : 'right'
    const targetSide = from < to ? 'left' : 'right'
    return { ...edge, sourceHandle: edge.sourceHandle + '-' + sourceSide, targetHandle: edge.targetHandle + '-' + targetSide,
      className: [edge.className, edge.source === tableId || edge.target === tableId ? 'erd-edge-active' : ''].filter(Boolean).join(' ') }
  })

  function autoLayout() {
    const sizes = new Map(nodes.map(node => [node.id, node.measured?.height ?? 0]))
    const positions = new Map(graph(tables, viewSize(), sizes).nodes.map(node => [node.id, node.position]))
    preference.positions = positions
    setNodes(current => current.map(node => ({ ...node, position: positions.get(node.id) ?? node.position })))
    requestAnimationFrame(() => { void flow.current?.fitView({ padding: .2, maxZoom: 1.2 }) })
  }

  return <div className="design-graph" ref={bounds}>
    <div className="graph-tools"><div className="graph-tools-primary">{tools}</div><Button variant="outline" disabled={!tables.length} onClick={autoLayout}><LayoutGrid /> 자동 배치</Button></div>
    {!tables.length && <div className="erd-empty"><div className="empty-workspace"><span className="empty-icon"><Table2 size={23} /></span>
      <h1>아직 테이블이 없습니다</h1><p>{editing ? '테이블을 추가해 설계를 시작하세요.' : 'DBT에게 설계를 요청하거나 편집 모드에서 테이블을 추가하세요.'}</p>
      {onImport && <Button variant="outline" onClick={onImport}><Upload /> 기존 데이터 가져오기</Button>}
    </div></div>}
    <ReactFlow<TableNode, Edge> nodes={shownNodes} edges={shownEdges} nodeTypes={nodeTypes} onNodesChange={onNodesChange}
      onInit={instance => {
        flow.current = instance
        if (newLayout.current && tables.length) {
          newLayout.current = false
          autoLayout()
        }
      }}
      onMoveEnd={(_, viewport) => { preference.viewport = viewport }}
      onNodeDragStop={(_, node) => { preference.positions.set(node.id, node.position) }}
      onNodeClick={(_, node) => onSelect(node.id)} nodesConnectable={false} deleteKeyCode={null}
      fitView={!preference.viewport} fitViewOptions={{ padding: .2, maxZoom: 1.2 }}
      defaultViewport={preference.viewport} minZoom={0.15}>
      <Background gap={18} size={1} color="var(--graph-dot)" />
      <Controls showInteractive={false} />
    </ReactFlow>
  </div>
}

export function TableDetails({ table, tables }: { table: Table; tables: Table[] }) {
  const name = (id: string) => table.columns.find(column => column.id === id)?.name ?? id
  return <div className="schema-inspector">
    {table.description && <p>{table.description}</p>}
    <ul>{table.columns.map(column => <li key={column.id}>
      <strong>{column.name}</strong> {typeLabel(column)} {flags(table, column).join(' · ')}
      {(column.not_null || table.primary_key.includes(column.id)) && ' · NOT NULL'}
      {column.default !== null && ' · DEFAULT ' + (typeof column.default === 'object' ? scalarText(column.default) : JSON.stringify(column.default))}
      {column.native?.auto_increment && ' · AUTO_INCREMENT'}
      {column.source?.default_expression && ' · DEFAULT ' + column.source.default_expression}
      {column.source?.generated_if_null && ' · GENERATED STORED'}
      {column.source?.on_update_current_timestamp && ' · 원본 ON UPDATE CURRENT_TIMESTAMP'}
      {column.source?.collation && ' · COLLATE ' + column.source.collation}
      {!!column.source?.choices?.length && ' · ' + JSON.stringify(column.source.choices)}
      {column.description && <div>{column.description}</div>}
    </li>)}</ul>
    <p>PRIMARY KEY ({table.primary_key.map(name).join(', ')})</p>
    {table.unique_keys.map((key, index) => <p key={index}>UNIQUE ({key.map(name).join(', ')})</p>)}
    {table.indexes.map(index => <p key={index.name}>{index.unique ? "UNIQUE " : ""}INDEX {index.name} ({index.columns.map(name).join(", ")})</p>)}
    {!!table.imported_checks?.length && <p>원본 복합 CHECK {table.imported_checks.length}개 · SQL 탭에서 정의를 확인할 수 있습니다.</p>}
    {table.checks.map((check, index) => <p key={index}>CHECK {name(check.column)} {check.op} {check.values.map(value => typeof value === 'object' ? scalarText(value) : JSON.stringify(value)).join(', ')}</p>)}
    {table.foreign_keys.map(key => {
      const parent = tables.find(item => item.id === key.target_table)
      return <p key={key.id}>FK ({key.columns.map(name).join(', ')}) → {parent?.name}
        ({key.target_columns.map(id => parent?.columns.find(col => col.id === id)?.name).join(', ')})
        {' · DELETE ' + key.on_delete + ' · UPDATE ' + key.on_update}</p>
    })}
  </div>
}

export function DesignWorkspace({ design, projectId }: { design: Design; projectId: string }) {
  const [notice, setNotice] = useState('')
  const [dialect, setDialect] = useState<SqlDialect>('sqlite')
  const [output, setOutput] = useState<{ sql: string; warnings: string[] } | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    setOutput(null); setError(''); setNotice('')
    if (dialect === 'sqlite') return
    let active = true
    api<{ sql: string; warnings: string[] }>('/projects/' + projectId + '/design/sql?dialect=' + dialect)
      .then(result => { if (active) setOutput(result) })
      .catch(reason => { if (active) setError(reason instanceof Error ? reason.message : 'SQL을 생성하지 못했습니다.') })
    return () => { active = false }
  }, [dialect, projectId, design.version])
  const ddl = dialect === 'sqlite' ? design.sql : output?.sql ?? ''
  return <section className="ddl">
    <div className="ddl-header"><div><strong>생성된 DDL</strong><span className="muted">설계 v{design.version}</span></div>
      <label>출력 DBMS <select value={dialect} onChange={event => {
        setOutput(null); setDialect(event.target.value as SqlDialect)
      }}><option value="sqlite">SQLite</option><option value="mariadb">MariaDB</option><option value="mysql">MySQL</option></select></label>
      <Button variant="outline" disabled={!ddl} onClick={async () => {
        try { await navigator.clipboard.writeText(ddl); setNotice('SQL을 복사했습니다.') }
        catch { setNotice('클립보드에 복사할 수 없습니다.') }
      }}><Copy /> 복사</Button>
      <Button variant="outline" disabled={!ddl} onClick={() => {
        const url = URL.createObjectURL(new Blob([ddl], { type: 'application/sql;charset=utf-8' }))
        const anchor = document.createElement('a')
        anchor.href = url
        anchor.download = dialect === 'sqlite' ? 'chatdbt-design.sql' : 'chatdbt-' + dialect + '-design.sql'
        document.body.append(anchor)
        anchor.click()
        anchor.remove()
        window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      }}><Download /> 다운로드</Button>
    </div>
    {error && <p role="alert" className="notice">{error}</p>}
    {output?.warnings.map(warning => <p key={warning} className="muted">{warning}</p>)}
    {notice && <p role="status" className="toast">{notice}</p>}
    <SqlEditor value={ddl} dialect={dialect} label="생성된 DDL" />
  </section>
}
