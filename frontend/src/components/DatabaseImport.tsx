import { useEffect, useRef, useState } from 'react'
import { CheckCircle2, Database, Upload, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { api, type Project } from '@/lib/api'

type Finding = {
  level: '지원' | '변환' | '주의' | '차단'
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

export function DatabaseImport({ close, openProject }: { close: () => void; openProject: (project: Project) => void }) {
  const modal = useRef<HTMLDialogElement>(null)
  const filePicker = useRef<HTMLInputElement>(null)
  const inFlight = useRef(false)
  const [file, setFile] = useState<File | null>(null)
  const [report, setReport] = useState<Report | null>(null)
  const [name, setName] = useState('')
  const [accepted, setAccepted] = useState(false)
  const [phase, setPhase] = useState<'analyzing' | 'importing' | null>(null)
  const [error, setError] = useState('')
  const [created, setCreated] = useState<Project | null>(null)

  useEffect(() => {
    const dialog = modal.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  function choose(next?: File) {
    if (!next || inFlight.current) return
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
    if (inFlight.current || !report?.token || !name.trim() || !accepted) return
    inFlight.current = true
    setPhase('importing')
    setError('')
    try {
      setCreated(await api<Project>('/imports/confirm', 'POST', { token: report.token, name: name.trim() }))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '가져오기에 실패했습니다.')
    } finally {
      inFlight.current = false
      setPhase(null)
    }
  }

  function dismiss() {
    if (inFlight.current) return
    if (created) openProject(created)
    else close()
  }

  return <dialog ref={modal} className="editor-dialog import-dialog" aria-labelledby="import-title"
    onCancel={event => { event.preventDefault(); dismiss() }}>
    <div className="dialog-header">
      <h2 id="import-title">데이터베이스 가져오기</h2>
      <Button variant="ghost" size="icon" aria-label="닫기" disabled={!!phase} onClick={dismiss}><X /></Button>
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
          <input type="file" hidden ref={filePicker} accept=".db,.sqlite,.sqlite3,.sql"
            onChange={event => { choose(event.target.files?.[0]); event.target.value = '' }} />
          <Button variant="outline" disabled={!!phase} onClick={() => filePicker.current?.click()}><Upload /> 파일 선택</Button>
          <small>SQLite DB 또는 SQLite·MySQL·MariaDB SQL 덤프 · 최대 8 MiB</small>
        </div>
        {report && <section className="import-report" aria-label="호환성 검사 결과">
          <h3>호환성 검사</h3>
          <p role="status"><strong>{report.compatible ? '가져올 수 있습니다' : '가져올 수 없습니다'}</strong> · {report.engine}</p>
          {report.columns !== null && <>
            <p>테이블 {report.tables.length}개 · 컬럼 {report.columns}개 · 외래키 {report.foreign_keys}개</p>
            <table>
              <thead><tr><th>테이블</th><th>컬럼</th><th>행</th><th>외래키</th><th>인덱스</th></tr></thead>
              <tbody>{report.tables.map(table => <tr key={table.name}><th scope="row">{table.name}</th><td>{table.columns}</td>
                <td>{table.rows.toLocaleString()}</td><td>{table.foreign_keys}</td><td>{table.indexes}</td></tr>)}</tbody>
            </table>
          </>}
          <ul>{report.findings.map((finding, index) => <li key={index}>
            <strong>{finding.level} · {finding.location}</strong>
            {finding.original && <p>{finding.original}{finding.target && ' → ' + finding.target}</p>}
            <p>{finding.reason} · {finding.impact}</p>
          </li>)}</ul>
          {report.compatible && <>
            <label className="import-name">새 프로젝트 이름
              <input value={name} onChange={event => setName(event.target.value)} maxLength={80} disabled={!!phase} />
            </label>
            <label className="import-confirm"><input type="checkbox" checked={accepted} disabled={!!phase}
              onChange={event => setAccepted(event.target.checked)} /> 검사 결과를 확인했으며 새 프로젝트로 가져옵니다.</label>
          </>}
        </section>}
        {error && <p className="import-error" role="alert">{error}</p>}
        {phase && <p role="status">{phase === 'analyzing' ? '파일 구조와 데이터를 분석하고 있습니다…' : '새 프로젝트에 데이터를 저장하고 있습니다…'}</p>}
      </>}
    </div>
    <div className="import-actions">
      {created ? <Button onClick={dismiss}>프로젝트 열기</Button> : <>
        <Button variant="ghost" disabled={!!phase} onClick={dismiss}>취소</Button>
        <Button variant={report?.compatible ? 'outline' : 'default'} disabled={!file || !!phase} onClick={analyzeFile}>
          {report ? '다시 분석' : '파일 분석'}
        </Button>
        {report?.compatible && <Button disabled={!name.trim() || !accepted || !!phase} onClick={confirm}>가져오기</Button>}
      </>}
    </div>
  </dialog>
}
