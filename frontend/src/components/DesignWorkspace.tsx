import { useEffect, useRef, useState } from 'react'
import { Background, Controls, Handle, Position, ReactFlow, useNodesState, useUpdateNodeInternals, type Edge, type Node, type NodeProps,
  type ReactFlowInstance, type Viewport, type XYPosition } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { Copy, Download, LayoutGrid, Table2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { SqlEditor } from './SqlEditor'

type Column = { id: string; name: string; description: string; type: string; not_null: boolean; unique: boolean; default: string | number | boolean | null }
type ForeignKey = { id: string; columns: string[]; target_table: string; target_columns: string[]; on_delete: string; on_update: string }
type Table = {
  id: string; name: string; description: string; columns: Column[]
  primary_key: string[]; unique_keys: string[][]; foreign_keys: ForeignKey[]
  checks: { column: string; op: string; values: unknown[] }[]
}
export type Design = { version: number; tables: Table[]; sql: string }
type TableNode = Node<{ table: Table; width: number; linked: Set<string>; entering?: boolean }, 'table'>
type LayoutPreference = { positions: Map<string, XYPosition>; viewport?: Viewport }
const layouts = new Map<string, LayoutPreference>()

function flags(table: Table, column: Column) {
  return [table.primary_key.includes(column.id) && 'PK',
    table.foreign_keys.some(key => key.columns.includes(column.id)) && 'FK',
    (column.unique || table.unique_keys.some(key => key.length === 1 && key[0] === column.id)) && 'UQ',
    (column.not_null || table.primary_key.includes(column.id)) && 'NN'].filter(flag => flag !== false)
}

function tableWidth(table: Table) {
  const header = table.name.length * 8 + 64
  const rows = table.columns.map(column =>
    column.name.length * 7.4 + column.type.length * 7 + flags(table, column).length * 25 + 38)
  return Math.min(336, Math.ceil(Math.max(192, header, ...rows)))
}

function TableNodeView({ id, data }: NodeProps<TableNode>) {
  const table = data.table
  const updateNode = useUpdateNodeInternals()
  useEffect(() => updateNode(id), [id, table.columns, data.width, updateNode])
  return <div className={`erd-table${data.entering ? ' erd-enter' : ''}`} style={{ width: data.width }}>
    <header><span className="erd-table-icon"><Table2 size={13} /></span><strong title={table.name}>{table.name}</strong><small>{table.columns.length}</small></header>
    <ul>{table.columns.map(column => <li key={column.id} className={data.linked.has(column.id) ? 'erd-linked' : undefined}>
      <Handle type="target" id={column.id + '-left'} position={Position.Left} isConnectable={false} />
      <Handle type="source" id={column.id + '-left'} position={Position.Left} isConnectable={false} />
      <span title={column.name} className="erd-column">{column.name}</span>
      <span className="erd-flags">{flags(table, column).map(flag => <small key={flag} data-flag={flag} title={{
        PK: '기본키', FK: '외래키', UQ: '고유값', NN: 'NOT NULL',
      }[flag]}>{flag}</small>)}</span><code>{column.type}</code>
      <Handle type="target" id={column.id + '-right'} position={Position.Right} isConnectable={false} />
      <Handle type="source" id={column.id + '-right'} position={Position.Right} isConnectable={false} />
    </li>)}</ul>
  </div>
}
const nodeTypes = { table: TableNodeView }

function graph(tables: Table[]) {
  // Deterministic grid layout with row heights based on the tallest table.
  const width = Math.min(4, Math.max(1, Math.ceil(Math.sqrt(tables.length))))
  const sizes = tables.map(tableWidth)
  const columnWidths = Array.from({ length: width }, (_, col) =>
    Math.max(0, ...sizes.filter((_, index) => index % width === col)))
  const linked = new Map(tables.map(table => [table.id, new Set<string>()]))
  for (const table of tables) {
    for (const key of table.foreign_keys) {
      key.columns.forEach(column => linked.get(table.id)?.add(column))
      key.target_columns.forEach(column => linked.get(key.target_table)?.add(column))
    }
  }
  let y = 0
  const nodes: TableNode[] = []
  for (let start = 0; start < tables.length; start += width) {
    const row = tables.slice(start, start + width)
    let x = 0
    row.forEach((table, column) => {
      nodes.push({ id: table.id, type: 'table', position: { x, y },
        data: { table, width: sizes[start + column], linked: linked.get(table.id)! } })
      x += columnWidths[column] + 65
    })
    y += Math.max(...row.map(table => table.columns.length)) * 34 + 102
  }
  const edges: Edge[] = tables.flatMap(table => table.foreign_keys.flatMap(key => key.columns.map((id, index) => ({
    id: `${key.id}:${id}:${key.target_columns[index]}`, source: table.id, target: key.target_table, type: 'smoothstep',
    sourceHandle: id, targetHandle: key.target_columns[index],
    ariaLabel: `${table.name}.${table.columns.find(col => col.id === id)?.name} → ${tables.find(item => item.id === key.target_table)?.name}.${
      tables.find(item => item.id === key.target_table)?.columns.find(col => col.id === key.target_columns[index])?.name}`,
  }))))
  return { nodes, edges }
}

function Diagram({ design, onSelect, projectId, tableId }: { design: Design; onSelect: (id: string) => void;
  projectId: string; tableId: string | null }) {
  const [preference] = useState(() => {
    const cached = layouts.get(projectId)
    if (cached) return cached
    const next: LayoutPreference = { positions: new Map() }
    layouts.set(projectId, next)
    return next
  })
  const [layout] = useState(() => graph(design.tables))
  const [nodes, setNodes, onNodesChange] = useNodesState(layout.nodes.map(node => ({
    ...node, position: preference.positions.get(node.id) ?? node.position,
  })))
  const [edges, setEdges] = useState(layout.edges)
  const flow = useRef<ReactFlowInstance<TableNode, Edge> | null>(null)

  useEffect(() => {
    const next = graph(design.tables)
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
  }, [design.tables, preference, setNodes])

  const related = new Set(edges.flatMap(edge => edge.source === tableId || edge.target === tableId ? [edge.source, edge.target] : []))
  const shownNodes = nodes.map(node => ({ ...node, selected: node.id === tableId,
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
    const positions = new Map(graph(design.tables).nodes.map(node => [node.id, node.position]))
    preference.positions = positions
    setNodes(current => current.map(node => ({ ...node, position: positions.get(node.id) ?? node.position })))
    requestAnimationFrame(() => { void flow.current?.fitView({ padding: .2, maxZoom: 1.2 }) })
  }

  return <div className="design-graph">
    <div className="graph-tools"><Button variant="outline" onClick={autoLayout}><LayoutGrid /> 자동 배치</Button></div>
    <ReactFlow<TableNode, Edge> nodes={shownNodes} edges={shownEdges} nodeTypes={nodeTypes} onNodesChange={onNodesChange}
      onInit={instance => { flow.current = instance }}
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

function TableDetails({ table, tables }: { table: Table; tables: Table[] }) {
  const name = (id: string) => table.columns.find(column => column.id === id)?.name ?? id
  return <details className="schema-inspector" open>
    <summary>{table.name} · 컬럼 및 제약조건</summary>
    {table.description && <p>{table.description}</p>}
    <ul>{table.columns.map(column => <li key={column.id}>
      <strong>{column.name}</strong> {column.type} {flags(table, column).join(' · ')}
      {(column.not_null || table.primary_key.includes(column.id)) && ' · NOT NULL'}
      {column.default !== null && ' · DEFAULT ' + JSON.stringify(column.default)}
      {column.description && <div>{column.description}</div>}
    </li>)}</ul>
    <p>PRIMARY KEY ({table.primary_key.map(name).join(', ')})</p>
    {table.unique_keys.map((key, index) => <p key={index}>UNIQUE ({key.map(name).join(', ')})</p>)}
    {table.checks.map((check, index) => <p key={index}>CHECK {name(check.column)} {check.op} {check.values.map(value => JSON.stringify(value)).join(', ')}</p>)}
    {table.foreign_keys.map(key => {
      const parent = tables.find(item => item.id === key.target_table)
      return <p key={key.id}>FK ({key.columns.map(name).join(', ')}) → {parent?.name}
        ({key.target_columns.map(id => parent?.columns.find(col => col.id === id)?.name).join(', ')})
        {' · DELETE ' + key.on_delete + ' · UPDATE ' + key.on_update}</p>
    })}
  </details>
}

export function DesignWorkspace({ design, tab, tableId, onSelect, projectId }: {
  design: Design; tab: 'ERD' | 'SQL'; tableId: string | null; onSelect: (id: string) => void; projectId: string
}) {
  const [notice, setNotice] = useState('')
  const table = design.tables.find(item => item.id === tableId)
  if (tab === 'SQL') return <section className="ddl">
    <div className="ddl-header"><div><strong>생성된 DDL</strong><span className="muted">SQLite · 설계 v{design.version}</span></div>
      <Button variant="outline" onClick={async () => {
        try { await navigator.clipboard.writeText(design.sql); setNotice('SQL을 복사했습니다.') }
        catch { setNotice('클립보드에 복사할 수 없습니다.') }
      }}><Copy /> 복사</Button>
      <Button variant="outline" onClick={() => {
        const url = URL.createObjectURL(new Blob([design.sql], { type: 'application/sql;charset=utf-8' }))
        const anchor = document.createElement('a')
        anchor.href = url
        anchor.download = 'chatdbt-design.sql'
        document.body.append(anchor)
        anchor.click()
        anchor.remove()
        window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      }}><Download /> 다운로드</Button>
    </div>
    {notice && <p role="status" className="toast">{notice}</p>}
    <SqlEditor value={design.sql} label="생성된 SQLite DDL" />
  </section>
  return <div className="design-editor">
    <Diagram key={projectId} design={design} onSelect={onSelect} projectId={projectId} tableId={tableId} />
    {table && <TableDetails key={table.id} table={table} tables={design.tables} />}
  </div>
}
