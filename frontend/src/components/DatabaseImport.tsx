import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { CheckCircle2, Database, Upload, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { confirmFileImport, type Project } from '@/lib/api'
import type { ImportTarget, TabularOutcome } from './TabularImport'

const TabularImport = lazy(() => import('./TabularImport').then(module => ({ default: module.TabularImport })))

type Finding = {
  level: '지원' | '변환' | '주의' | '미지원' | '차단'
  location: string
  original: string | null
  target: string | null
  reason: string
  impact: string
}

type Report = {
  token: string | null
  filename: string
  size: number
  engine: string
  compatible: boolean
  columns: number | null
  foreign_keys: number | null
  findings: Finding[]
  tables: { name: string; columns: number; rows: number; foreign_keys: number; indexes: number }[]
}

function FindingItem({ finding }: { finding: Finding }) {
  return <li data-level={finding.level}>
    <strong>{finding.level} · {finding.location}</strong>
    {finding.original && <p>{finding.original}{finding.target && ' → ' + finding.target}</p>}
    <p>{finding.reason} · {finding.impact}</p>
  </li>
}

export function DatabaseImport({ close, openProject, target, inserted, destinationId }: {
  close: () => void; openProject: (project: Project) => void; target?: ImportTarget
  destinationId?: string
  inserted?: (counts: { row_count: number; table_count: number }) => void
}) {
  const modal = useRef<HTMLDialogElement>(null)
  const filePicker = useRef<HTMLInputElement>(null)
  const inFlight = useRef(false)
  const [file, setFile] = useState<File | null>(null)
  const [report, setReport] = useState<Report | null>(null)
  const [name, setName] = useState('')
  const [accepted, setAccepted] = useState(false)
  const [phase, setPhase] = useState<'analyzing' | 'importing' | null>(null)
  const [error, setError] = useState('')
  const [tabResult, setTabResult] = useState<TabularOutcome | null>(null)
  const [tabBusy, setTabBusy] = useState(false)
  const [pick, setPick] = useState(0)
  const tabular = !!file && /\.(?:xlsx|csv)$/i.test(file.name)
  const [created, setCreated] = useState<Project | null>(null)

  const supported = report?.findings.filter(item => item.level === "지원") ?? []
  const differences = report?.findings.filter(item => item.level !== "지원") ?? []
  const records = report?.tables.reduce((count, table) => count + table.rows, 0)

  useEffect(() => {
    const dialog = modal.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  function choose(next?: File) {
    if (!next || inFlight.current || tabBusy || tabResult) return
    if (target && !/\.(?:xlsx|csv)$/i.test(next.name)) { setError('일괄 등록은 .xlsx와 .csv 파일을 지원합니다.'); return }
    setPick(value => value + 1)
    setFile(next)
    setName(next.name.replace(/\.[^.]+$/, '').slice(0, 80))
    setReport(null)
    setAccepted(false)
    setError('')
  }

  async function analyzeFile() {
    if (!file || inFlight.current) return
    inFlight.current = true
    setReport(null)
    setAccepted(false)
    setError('')
    setPhase('analyzing')
    try {
      if (file.size > 8 * 1024 * 1024) throw new Error('8 MiB 이하 파일을 선택해 주세요.')
      const response = await fetch('/api/imports/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream', 'X-Import-Filename': encodeURIComponent(file.name) },
        body: file,
      })
      const result = await response.json()
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '파일 분석에 실패했습니다.')
      setReport(result)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '파일 분석에 실패했습니다.')
    } finally {
      inFlight.current = false
      setPhase(null)
    }
  }

  async function confirm() {
    if (inFlight.current || !report?.token || (!destinationId && !name.trim()) || !accepted) return
    inFlight.current = true
    setPhase('importing')
    setError('')
    try {
      setCreated(await confirmFileImport(report.token, name.trim(), destinationId))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '가져오기에 실패했습니다.')
    } finally {
      inFlight.current = false
      setPhase(null)
    }
  }

  function dismiss() {
    if (inFlight.current || tabBusy) return
    if (created) openProject(created)
    else if (tabResult?.project) openProject(tabResult.project)
    else if (tabResult && inserted) inserted(tabResult.counts)
    else close()
  }

  return <dialog ref={modal} className={"editor-dialog import-dialog" + (report && !created ? " import-reviewed" : "")} aria-labelledby="import-title"
    onCancel={event => { event.preventDefault(); dismiss() }}>
    <div className="dialog-header">
      <h2 id="import-title">{target ? target.table + " 테이블 일괄 등록" : "데이터베이스 가져오기"}</h2>
      <Button variant="ghost" size="icon" aria-label="닫기" disabled={!!phase || tabBusy} onClick={dismiss}><X /></Button>
    </div>
    <div className="import-content">
      {created ? <div className="import-success" role="status">
        <CheckCircle2 /><h3>가져오기 완료</h3>
        <p>{created.name} 프로젝트에 검증된 구조와 데이터를 저장했습니다.</p>
      </div> : <>
        <div className="import-drop" onDragOver={event => event.preventDefault()}
          onDrop={event => { event.preventDefault(); choose(event.dataTransfer.files[0]) }}>
          <Database size={23} aria-hidden="true" />
          <p>{file ? <><strong>{file.name}</strong> · {file.size.toLocaleString()} B</> : '파일을 여기에 끌어 놓으세요.'}</p>
          <input type="file" hidden ref={filePicker} accept={target ? ".xlsx,.csv" : ".db,.sqlite,.sqlite3,.sql,.xlsx,.csv"}
            onChange={event => { choose(event.target.files?.[0]); event.target.value = '' }} />
          <Button variant="outline" disabled={!!phase || tabBusy || !!tabResult} onClick={() => filePicker.current?.click()}><Upload /> 파일 선택</Button>
          <small>{target ? 'Excel (.xlsx), CSV (.csv)' : 'SQLite (.db, .sqlite, .sqlite3), SQLite·MariaDB·MySQL 덤프 (.sql), Excel (.xlsx), CSV (.csv)'} · 최대 8 MiB</small>
          {!target && <small>MariaDB·MySQL 덤프는 SQLite로 변환되며, 일부 데이터베이스 전용 기능은 지원되지 않을 수 있습니다.</small>}
        </div>
        {tabular && <Suspense fallback={<p role="status">가져오기 설정을 불러오고 있습니다…</p>}>
          <TabularImport key={pick} file={file!} name={name} target={target} destinationId={destinationId} close={close}
            openProject={openProject} inserted={inserted} onBusy={setTabBusy} onResult={setTabResult} />
        </Suspense>}
        {report && <section className="import-report" aria-label="호환성 검사 결과">
          <h3>호환성 검사</h3>
          <p role="status"><strong>{report.compatible ? '가져올 수 있습니다' : '가져올 수 없습니다'}</strong> · {report.engine}</p>
          {report.columns !== null && <p className="import-counts">테이블 <b>{report.tables.length}</b>개 · 컬럼 <b>{report.columns}</b>개 · 레코드 <b>{records?.toLocaleString()}</b>행</p>}
          <div className="import-findings" tabIndex={0} role="region" aria-label="상세 검사 결과">
            {!!differences.length && <ul>{differences.map((finding, index) => <FindingItem key={index} finding={finding} />)}</ul>}
            {!!supported.length && <details><summary>정상 지원 상세 검사 {supported.length}건</summary>
              <table>
                <thead><tr><th>테이블</th><th>컬럼</th><th>행</th><th>외래키</th><th>인덱스</th></tr></thead>
                <tbody>{report.tables.map(table => <tr key={table.name}><th scope="row">{table.name}</th>
                  <td>{table.columns}</td><td>{table.rows.toLocaleString()}</td><td>{table.foreign_keys}</td><td>{table.indexes}</td></tr>)}</tbody>
              </table>
              <ul>{supported.map((finding, index) => <FindingItem key={index} finding={finding} />)}</ul>
            </details>}
          </div>
        </section>}
        {error && <p className="import-error" role="alert">{error}</p>}
        {phase && <p role="status">{phase === 'analyzing' ? '파일 구조와 데이터를 분석하고 있습니다…' : destinationId ? '현재 프로젝트에 데이터를 저장하고 있습니다…' : '새 프로젝트에 데이터를 저장하고 있습니다…'}</p>}
      </>}
    </div>
    {report?.compatible && !created && <div className="import-approval">
      {!destinationId && <label className="import-name">새 프로젝트 이름
        <input value={name} onChange={event => setName(event.target.value)} maxLength={80} disabled={!!phase} />
      </label>}
      <label className="import-confirm"><input type="checkbox" checked={accepted} disabled={!!phase}
        onChange={event => setAccepted(event.target.checked)} /> 검사 결과를 확인했으며 {destinationId ? '현재 프로젝트에' : '새 프로젝트로'} 가져옵니다.</label>
      <p id="import-approval-hint" className="muted" aria-live="polite">{!accepted
        ? '확인란을 선택하면 가져오기를 진행할 수 있습니다.'
        : !destinationId && !name.trim() ? '새 프로젝트 이름을 입력해 주세요.' : ''}</p>
    </div>}
    {!tabResult && <div className="import-actions">
      {created ? <Button onClick={dismiss}>프로젝트 열기</Button> : <>
        <Button variant="ghost" disabled={!!phase || tabBusy} onClick={dismiss}>취소</Button>
        {!tabular && !target && <Button variant={report?.compatible ? 'outline' : 'default'} disabled={!file || !!phase} onClick={analyzeFile}>
          {report ? '다시 분석' : '파일 분석'}
        </Button>}
        {report?.compatible && <Button disabled={(!destinationId && !name.trim()) || !accepted || !!phase} aria-describedby="import-approval-hint" onClick={confirm}>가져오기</Button>}
      </>}
    </div>}
  </dialog>
}
