import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { api, type Analysis } from '@/lib/api'
import type { Design } from './DesignWorkspace'
import './design-review.css'

const coverageLabel = { covered: '반영됨', partial: '부분 반영', missing: '미반영', application: '별도 업무 로직 필요', unknown: '정보 부족' }

export function AnalysisCard({ analysis, disabled, onResolve, onCancel }: {
  analysis: Analysis; disabled: boolean; onResolve: (message: string) => void; onCancel: () => void
}) {
  const [selected, setSelected] = useState<Record<number, number>>({})
  const [note, setNote] = useState('')
  const blocked = analysis.state === 'conflict' || analysis.state === 'ambiguity'
  const needsAttention = analysis.coverage?.filter(item => item.status !== 'covered') ?? []
  if (!blocked && !analysis.assumptions.length && !analysis.coverage?.length) return null
  return <section className="design-analysis" aria-label="요구사항 분석">
    <strong>{analysis.state === 'conflict' ? `요구사항 충돌 ${analysis.conflicts.length}건` :
      analysis.state === 'ambiguity' ? '업무 규칙 확인' : '요구사항 반영 검사'}</strong>
    {analysis.closed && <p>{analysis.closed === 'resolved' ? '해결됨' : '요청 취소됨'}</p>}
    {analysis.conflicts.map((conflict, index) => <fieldset key={index} disabled={disabled || !!analysis.closed}>
      <legend>{conflict.title}</legend>
      {conflict.quotes.map(quote => <blockquote key={quote}>{quote}</blockquote>)}
      <p>{conflict.reason}</p>
      <p>{conflict.question}</p>
      {!analysis.closed && <select aria-label={conflict.title + ' 해결 방안'} value={selected[index] ?? ''}
        onChange={event => setSelected(previous => ({ ...previous, [index]: event.target.value ? Number(event.target.value) : -1 }))}>
        <option value="">해결 방안 선택</option>
        {conflict.options.map((option, optionIndex) => <option key={optionIndex} value={optionIndex}>{option}</option>)}
        <option value="-1">직접 설명</option>
      </select>}
    </fieldset>)}
    {blocked && !analysis.closed && <>
      <textarea rows={2} value={note} onChange={event => setNote(event.target.value)} maxLength={4000}
        aria-label="해결 방안 직접 설명" placeholder="적용할 정책을 직접 설명할 수 있어요." />
      <div className="db-toolbar">
        <Button variant="outline" disabled={disabled} onClick={onCancel}>요청 취소</Button>
        <Button disabled={disabled || (!note.trim() && (!analysis.conflicts.length ||
          !analysis.conflicts.every((_, index) => (selected[index] ?? -1) >= 0)))} onClick={() => {
          const options = analysis.conflicts.flatMap((item, index) =>
            (selected[index] ?? -1) >= 0 ? [`${item.title}: ${item.options[selected[index]]}`] : [])
          onResolve(['앞선 설계 요청의 적용 정책입니다.', ...options, note.trim()].filter(Boolean).join('\n'))
        }}>정책 답변 보내기</Button>
      </div>
    </>}
    {analysis.assumptions.length > 0 && <details><summary>적용한 가정 {analysis.assumptions.length}건</summary>
      <ul>{analysis.assumptions.map((item, index) => <li key={index}>{item}</li>)}</ul></details>}
    {needsAttention.map((item, index) => <p key={index}><b>{coverageLabel[item.status]}</b> · {item.detail}</p>)}
    {!!analysis.unverified && <p role="status">원문 근거가 일치하지 않은 검사 항목 {analysis.unverified}건은 결과에서 제외했습니다.</p>}
    {!!analysis.coverage?.length && <details><summary>반영 검사 상세</summary>
      {analysis.coverage.map((item, index) => <p key={index}><b>{coverageLabel[item.status]}</b> · “{item.quote}” · {item.detail}</p>)}</details>}
  </section>
}

const severityLabel = { error: '오류', warning: '주의', suggestion: '개선 제안' }
type Finding = { id: string; severity: keyof typeof severityLabel; method: 'rule' | 'ai'; title: string;
  references: { table: string; columns: string[] }[]; problem: string; evidence: string; impact: string;
  recommendation: string; fixable: boolean }
type Report = { version: number; checked_at: number; items: Finding[]; failure: string | null }
type Snapshot = { version: number; report: Report | null }
type Preview = { request_id: string; changes: string[]; risks: string[]; migration: string | null; proposed_sql: string; previous_sql: string }

export function DiagnosisPanel({ projectId, design, built, onTable, onChanged }: {
  projectId: string; design: Design | null; built: boolean; onTable: (id: string) => void; onChanged: () => Promise<void>
}) {
  const [target, setTarget] = useState<'draft' | 'built'>('draft')
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [filter, setFilter] = useState<'all' | Finding['severity']>('all')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const base = '/projects/' + projectId
  const route = base + '/diagnosis?target=' + target
  const report = snapshot?.report
  const version = target === 'draft' ? design?.version : snapshot?.version
  const stale = !!report && report.version !== version

  useEffect(() => {
    let current = true
    setLoading(true)
    api<Snapshot>(route).then(value => { if (current) setSnapshot(value) })
      .catch(reason => { if (current) setError(String(reason.message)) })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [route, design?.version])

  async function run(action: () => Promise<void>) {
    if (busy) return
    setBusy(true); setError('')
    try { await action() } catch (reason) { setError(reason instanceof Error ? reason.message : '작업에 실패했습니다.') }
    finally { setBusy(false) }
  }

  return <section className="diagnosis-panel" aria-label="데이터베이스 설계 진단">
    <header><h1>데이터베이스 설계 진단</h1>
      <div className="db-toolbar">
        <label>진단 대상 <select value={target} disabled={busy || !!preview} onChange={event => {
          setSnapshot(null); setError(''); setTarget(event.target.value as typeof target)
        }}><option value="draft">설계 초안</option><option value="built" disabled={!built}>실제 DB 적용 구조</option></select></label>
        <span className="muted">버전 {version ?? '—'}</span>
        <Button disabled={busy || loading || !!preview || (target === 'draft' && !design?.tables.length)}
          onClick={() => void run(async () => setSnapshot(await api<Snapshot>(route, 'POST')))}>진단 실행</Button>
      </div>
      {target === 'built' && <p className="muted">실제 DB에 적용된 스키마 버전의 진단입니다.</p>}
      {report && <p className="muted">마지막 진단 {new Date(report.checked_at * 1000).toLocaleString()}{stale && ` · 이전 버전 v${report.version} 결과`}</p>}
    </header>
    {loading && <p role="status">진단 결과를 불러오는 중…</p>}
    {busy && <p role="status">처리 중…</p>}
    {error && <p className="notice" role="alert">{error}</p>}
    {report?.failure && <p className="notice" role="alert">{report.failure}</p>}
    {!loading && !report && !error && <p className="muted">저장된 진단이 없습니다. 현재 구조를 검사하려면 진단을 실행하세요.</p>}
    {report && <>
      <div className="diagnosis-filters" aria-label="진단 필터">
        <Button variant={filter === 'all' ? 'default' : 'outline'} aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>전체 {report.items.length}</Button>
        {(Object.keys(severityLabel) as Finding['severity'][]).map(level =>
          <Button key={level} variant={filter === level ? 'default' : 'outline'} aria-pressed={filter === level} onClick={() => setFilter(level)}>
            {severityLabel[level]} {report.items.filter(item => item.severity === level).length}
          </Button>)}
      </div>
      {!report.items.length && !report.failure && <p>이번 검사에서 발견된 문제가 없습니다.</p>}
      {report.items.filter(item => filter === 'all' || filter === item.severity).map(item => <article key={item.id}>
        <p className="muted">{severityLabel[item.severity]} · {item.method === 'rule' ? '규칙 기반' : 'AI 분석'}</p>
        <h2>{item.title}</h2><p>{item.problem}</p>
        <div className="db-toolbar">{item.references.map(ref => {
          const id = target === 'draft' ? design?.tables.find(table => table.name === ref.table)?.id : undefined
          const label = [ref.table, ...ref.columns].join(' · ')
          return id ? <Button variant="outline" key={label} onClick={() => onTable(id)}>{label}</Button> : <span key={label}>{label}</span>
        })}</div>
        <dl><dt>근거</dt><dd>{item.evidence}</dd><dt>영향</dt><dd>{item.impact}</dd><dt>개선 방안</dt><dd>{item.recommendation}</dd></dl>
        {item.fixable && target === 'draft' && <Button variant="outline" disabled={stale || busy || !!preview}
          onClick={() => void run(async () => setPreview(await api<Preview>(base + '/diagnosis/' + item.id + '/preview', 'POST')))}>개선안 확인</Button>}
      </article>)}
    </>}
    {preview && <section className="diagnosis-preview" aria-label="설계 변경 미리보기">
      <h2>설계 변경 미리보기</h2>
      <ul>{[...preview.changes, ...preview.risks].map((change, index) => <li key={index}>{change}</li>)}</ul>
      {preview.migration && <p>{preview.migration}</p>}
      <details><summary>이전 DDL</summary><pre>{preview.previous_sql}</pre></details>
      <details><summary>제안 DDL</summary><pre>{preview.proposed_sql}</pre></details>
      <div className="db-toolbar">{[false, true].map(approve => <Button key={String(approve)}
        variant={approve ? 'default' : 'outline'} disabled={busy} onClick={() => void run(async () => {
          await api(base + '/design/edits/' + preview.request_id, 'POST', { approve })
          setPreview(null)
          if (approve) await onChanged()
        })}>{approve ? '초안에 적용' : '취소'}</Button>)}</div>
    </section>}
  </section>
}
