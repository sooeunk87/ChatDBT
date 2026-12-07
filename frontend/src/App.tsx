import { lazy, Suspense, useEffect, useRef, useState, type CSSProperties, type FormEvent } from 'react'
import { ArrowUp, Bot, CheckCircle2, ChevronRight, CircleAlert, CircleHelp, Clock3, CodeXml, Database, Folder, GitFork, Layers3, LogOut, Moon,
  PanelLeft, PanelRight, Pencil, Plus, RotateCcw, Search, Settings2, Sun, Table2, Trash2, Upload, X, XCircle } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { DesignWorkspace, type Design } from '@/components/DesignWorkspace'
import { DatabaseWorkspace, ResultGrid } from '@/components/DatabaseWorkspace'
import { DatabaseImport } from '@/components/DatabaseImport'
import { ErdEditor } from '@/components/ErdEditor'
import { GuideDialog, isGuideHidden } from '@/components/GuideDialog'
import { AnalysisCard, DiagnosisPanel } from '@/components/DesignReview'
import { api, type Health, type Project, type Turn } from '@/lib/api'
import { useWorkspaceChrome } from '@/lib/workspace'

const tabs = [
  { name: 'ERD', icon: GitFork },
  { name: 'SQL', icon: CodeXml },
  { name: '데이터', icon: Table2 },
  { name: '진단', icon: CircleAlert },
] as const
const examples = ['학교 출결 관리', '온라인 쇼핑몰', '도서관 대출 관리']
const draftExamples = ['현재 테이블 구조 설명해 줘', '테이블 간 관계 설명해 줘', '설계에서 개선할 점을 알려 줘']
const builtExamples = ['테이블 구조 설명해 줘', '데이터 현황 알려 줘', '테이블 간 관계 설명해 줘']
const AssistantMessage = lazy(() => import('@/components/AssistantMessage').then(module => ({ default: module.AssistantMessage })))
type DialogState = { kind: 'create' } | { kind: 'rename' | 'delete'; project: Project } | { kind: 'settings' }
const errorText = (value: unknown) => value instanceof Error ? value.message : '요청에 실패했습니다.'
const projectPath = (id: string) => '/projects/' + id
type DatabaseState = 'unbuilt' | 'built' | 'outdated'
const resultIcons = { applied: CheckCircle2, confirmation: Clock3, failed: CircleAlert, cancelled: XCircle }

function ResultIcon({ status }: { status: keyof typeof resultIcons }) {
  const Icon = resultIcons[status]
  return <Icon size={15} aria-hidden="true" />
}

function DbtAvatar({ size = 15 }: { size?: number }) {
  return <span className="dbt-avatar" aria-hidden="true"><Bot size={size} strokeWidth={1.7} /></span>
}

function changeCounts(changes: string[]) {
  const groups = new Map<string, number>()
  changes.forEach(change => {
    const pattern = [
      [/ 테이블 추가$/, '테이블 추가'], [/: 컬럼 추가$/, '컬럼 추가'], [/: 외래키 설정$/, '외래키 설정'],
      [/: 키 설정$/, '키 설정'], [/: 컬럼 수정$/, '컬럼 수정'], [/: 컬럼 삭제$/, '컬럼 삭제'],
      [/: 테이블 삭제$/, '테이블 삭제'],
    ] as const
    const match = pattern.find(([regex]) => regex.test(change))
    if (match) groups.set(match[1], (groups.get(match[1]) ?? 0) + 1)
  })
  return [...groups.entries()].map(([label, count]) => {
    const split = label.lastIndexOf(' ')
    return `${label.slice(0, split)} ${count}개 ${label.slice(split + 1)}`
  })
}

export default function App() {
  const chrome = useWorkspaceChrome()
  const [showGuide, setShowGuide] = useState(() => !isGuideHidden())
  const [showImport, setShowImport] = useState<boolean | string>(false)
  const guideHelp = useRef<HTMLButtonElement>(null)
  const [projects, setProjects] = useState<Project[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [turns, setTurns] = useState<Turn[]>([])
  const [design, setDesign] = useState<Design | null>(null)
  const [tableId, setTableId] = useState<string | null>(null)
  const [deciding, setDeciding] = useState(false)
  const [draft, setDraft] = useState('')
  const [tab, setTab] = useState<(typeof tabs)[number]['name']>('ERD')
  const [health, setHealth] = useState<Health | null>(null)
  const [error, setError] = useState('')
  const [chatError, setChatError] = useState('')
  const [loadingChat, setLoadingChat] = useState(false)
  const [dialog, setDialog] = useState<DialogState | null>(null)
  const [name, setName] = useState('')
  const [saving, setSaving] = useState(false)
  const [dialogError, setDialogError] = useState('')
  const [search, setSearch] = useState('')
  const [databaseState, setDatabaseState] = useState<DatabaseState | 'unknown' | null>(null)
  const [toast, setToast] = useState('')
  const [manualDirty, setManualDirty] = useState(false)
  const [leaveNotice, setLeaveNotice] = useState(false)
  useEffect(() => {
    if (!manualDirty) return
    function warn(event: BeforeUnloadEvent) { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [manualDirty])
  const active = useRef<string | null>(null)
  const sends = useRef(new Set<string>())
  const modal = useRef<HTMLDialogElement>(null)
  const transcript = useRef<HTMLDivElement>(null)
  const composer = useRef<HTMLTextAreaElement>(null)
  const project = projects.find(item => item.id === selected)
  const pending = turns.some(turn => turn.status === 'pending')
  const last = turns.at(-1)
  const actualBuilt = databaseState === 'built' || databaseState === 'outdated'
  const emptyChatMode = !project ? 'none' : actualBuilt ? 'built' : !design || !databaseState || databaseState === 'unknown'
    ? 'loading' : design.tables.length ? 'draft' : 'new'
  const emptyChat = {
    none: { title: '어떤 데이터베이스를 구상하고 있나요?', description: '프로젝트를 만들면 대화를 시작할 수 있어요.', examples: [] },
    new: { title: '어떤 데이터베이스를 구상하고 있나요?', description: '목적이나 필요한 데이터를 이야기해 주세요.', examples },
    draft: { title: '데이터베이스 설계를 이어가 볼까요?', description: '테이블 구조를 수정하거나 데이터베이스 설계를 구체화할 수 있어요.', examples: draftExamples },
    built: { title: '데이터베이스에 대해 무엇이 궁금한가요?', description: '현재 데이터베이스의 구조를 분석하거나 데이터를 조회하고 관리할 수 있어요.', examples: builtExamples },
    loading: { title: '프로젝트 상태 확인 중', description: '', examples: [] },
  }[emptyChatMode]
  const awaitingConfirmation = turns.some(turn => turn.work?.status === "confirmation")
  const tables = design?.tables ?? []
  const visibleTables = tables.filter(table => table.name.toLowerCase().includes(search.trim().toLowerCase()))

  function mayNavigate() {
    if (manualDirty) { setLeaveNotice(true); return false }
    return true
  }

  function switchTab(next: typeof tab) {
    if (next === tab) return
    if (mayNavigate()) setTab(next)
  }

  function select(id: string | null) {
    if (active.current === id || !mayNavigate()) return
    active.current = id
    setSelected(id)
    setTurns([])
    setDesign(null)
    setTableId(null)
    setChatError('')
    setDraft('')
    setSearch('')
    setDatabaseState(null)
    setLoadingChat(Boolean(id))
  }

  function checkHealth() {
    api<Health>('/health').then(setHealth).catch(() => setHealth(null))
  }

  useEffect(() => {
    let cancelled = false
    checkHealth()
    api<Project[]>('/projects').then(items => {
      if (cancelled) return
      setProjects(items)
    }).catch(reason => { if (!cancelled) setError(errorText(reason)) })
    return () => { cancelled = true }
  }, [])

  async function refreshDesign(id: string) {
    const next = await api<Design>(projectPath(id) + '/design?exact=true')
    if (active.current === id) setDesign(previous => previous && previous.version > next.version ? previous : next)
  }

  async function refreshDatabase(id: string) {
    const state = await api<{ status: DatabaseState }>(projectPath(id) + '/database')
    if (active.current === id) setDatabaseState(state.status)
  }

  useEffect(() => {
    if (selected) void refreshDatabase(selected).catch(() => { if (active.current === selected) setDatabaseState('unknown') })
  }, [selected, design?.version, turns])

  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast(''), 3600)
    return () => window.clearTimeout(timer)
  }, [toast])

  useEffect(() => {
    if (!selected) return
    let cancelled = false
    void refreshDesign(selected).catch(reason => { if (!cancelled && active.current === selected) setChatError(errorText(reason)) })
    api<Turn[]>(projectPath(selected) + '/chat')
      .then(result => { if (!cancelled && active.current === selected) setTurns(result) })
      .catch(reason => { if (!cancelled && active.current === selected) setChatError(errorText(reason)) })
      .finally(() => { if (!cancelled && active.current === selected) setLoadingChat(false) })
    return () => { cancelled = true }
  }, [selected])

  useEffect(() => {
    if (!selected || !pending) return
    let cancelled = false
    let polling = false
    const timer = window.setInterval(async () => {
      if (polling || sends.current.has(selected)) return
      polling = true
      try {
        const rows = await api<Turn[]>(projectPath(selected) + '/chat')
        if (!cancelled && active.current === selected && !sends.current.has(selected)) {
          setTurns(rows)
          await refreshDesign(selected)
        }
      } catch {
        // Keep the current transcript while the server reconnects.
      } finally {
        polling = false
      }
    }, 1600)
    return () => { cancelled = true; window.clearInterval(timer) }
  }, [selected, pending])

  useEffect(() => { if (transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight }, [turns, chrome.settings.right.collapsed])
  useEffect(() => { if (dialog && !modal.current?.open) modal.current?.showModal() }, [dialog])

  function show(next: DialogState) {
    if (next.kind !== 'settings' && !mayNavigate()) return
    setDialogError('')
    setName(next.kind === 'rename' ? next.project.name : '')
    setDialog(next)
    if (next.kind === 'settings') checkHealth()
  }

  async function saveProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!dialog || dialog.kind === 'settings' || saving) return
    setSaving(true)
    setDialogError('')
    try {
      if (dialog.kind === 'create') {
        const item = await api<Project>('/projects', 'POST', { name })
        setProjects(items => [item, ...items])
        select(item.id)
      } else if (dialog.kind === 'rename') {
        const item = await api<Project>(projectPath(dialog.project.id), 'PATCH', { name })
        setProjects(items => items.map(row => row.id === item.id ? item : row))
      } else {
        await api<void>(projectPath(dialog.project.id), 'DELETE')
        const remaining = projects.filter(row => row.id !== dialog.project.id)
        setProjects(remaining)
        if (active.current === dialog.project.id) select(remaining[0]?.id ?? null)
      }
      setError('')
      setDialog(null)
      setToast(dialog.kind === 'create' ? '프로젝트를 만들었습니다.' : dialog.kind === 'rename' ? '프로젝트 이름을 저장했습니다.' : '프로젝트를 삭제했습니다.')
    } catch (reason) {
      setDialogError(errorText(reason))
    } finally {
      setSaving(false)
    }
  }

  async function send(retry?: Turn, resolution?: { message: string; requestId: string }, override?: string) {
    const id = selected
    const message = retry?.message ?? resolution?.message ?? override ?? draft.trim()
    if (!id || !message || manualDirty || loadingChat || pending || awaitingConfirmation || sends.current.has(id)) return
    if ([...message].length > 12000) {
      setChatError('메시지가 12,000자를 초과해 전송되지 않았습니다. 내용을 줄여 다시 보내 주세요.')
      return
    }
    const request_id = retry?.request_id ?? (crypto.randomUUID?.() ?? '10000000-1000-4000-8000-100000000000'.replace(
      /[018]/g, digit => (Number(digit) ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> Number(digit) / 4).toString(16),
    ))
    const attempt: Turn = { request_id, message, status: 'pending', reply: null }
    sends.current.add(id)
    setChatError('')
    if (!retry && !override) setDraft('')
    setTurns(rows => retry ? rows.map(row => row.request_id === request_id ? attempt : row) : [...rows, attempt])
    try {
      const response = await api<Turn>(projectPath(id) + '/chat', 'POST', {
        request_id, message, resolve_request_id: resolution?.requestId,
      })
      const rows = await api<Turn[]>(projectPath(id) + '/chat')
      if (active.current === id) setTurns(rows)
      if (active.current === id && response.work?.status === 'applied' && response.work.changes?.length) setToast('설계 변경을 저장했습니다.')
      await refreshDesign(id)
    } catch (reason) {
      if (active.current === id) setChatError(errorText(reason))
      let rows: Turn[] | undefined
      try {
        rows = await api<Turn[]>(projectPath(id) + '/chat')
      } catch { /* Retain the local request ID for a safe retry. */ }
      if (active.current === id) {
        setTurns(previous => {
          if (rows?.some(row => row.request_id === request_id)) return rows
          const failed = { ...attempt, status: 'failed' as const }
          return [...(rows ?? previous).filter(row => row.request_id !== request_id), failed]
        })
      }
    } finally {
      sends.current.delete(id)
    }
  }

  async function cancelAnalysis(turn: Turn) {
    const id = selected
    if (!id) return
    try {
      await api(projectPath(id) + '/design/analysis/' + turn.request_id + '/cancel', 'POST')
      const rows = await api<Turn[]>(projectPath(id) + '/chat')
      if (active.current === id) setTurns(rows)
    } catch (reason) {
      if (active.current === id) setChatError(errorText(reason))
    }
  }

  async function decide(turn: Turn, approve: boolean) {
    const id = selected
    if (!id || deciding || manualDirty) return
    setDeciding(true)
    setChatError('')
    try {
      let changed: number | undefined
      if (turn.work?.data_proposal) {
        const outcome = await api<{ changed?: number }>(projectPath(id) + '/database/proposals/' + turn.request_id, 'POST', { approve })
        changed = outcome.changed
        const rows = await api<Turn[]>(projectPath(id) + '/chat')
        if (active.current === id) setTurns(rows)
      } else {
        const result = await api<Turn>(projectPath(id) + '/design/proposals/' + turn.request_id, 'POST', { approve })
        if (active.current === id) setTurns(rows => rows.map(row => row.request_id === turn.request_id ? result : row))
      }
      await refreshDesign(id)
      if (active.current === id) setToast(approve ? (changed === undefined ? '변경을 적용했습니다.' : changed + (turn.message.startsWith('더미 데이터 생성 · ') ? '행을 등록했습니다.' : '행을 변경했습니다.')) : '변경을 취소했습니다.')
    } catch (reason) {
      if (active.current === id) setChatError(errorText(reason))
    } finally {
      setDeciding(false)
    }
  }

  return (
    <div className={`workspace${chrome.dragging ? ' is-resizing' : ''}`} style={{
      '--panel-left': chrome.effective.left + 'px', '--panel-right': chrome.effective.right + 'px',
    } as CSSProperties}>
      <header className="topbar">
        <div className="brand"><span className="brand-icon"><Database size={16} /></span>ChatDBT</div>
        <div className="current-project"><ChevronRight size={13} /><span title={project?.name}>{project?.name ?? '프로젝트 없음'}</span>
        </div>
        <div className="header-actions">
          {health?.auth_required && <Button variant="ghost" size="icon" aria-label="로그아웃" title="로그아웃"
            onClick={() => { if (mayNavigate()) void api('/auth/logout', 'POST').then(() => window.location.replace('/login'))
              .catch(reason => setChatError(errorText(reason))) }}><LogOut /></Button>}
          <Button ref={guideHelp} variant="ghost" size="icon" aria-label="사용 가이드 다시 보기"
            title="사용 가이드 다시 보기" onClick={() => setShowGuide(true)}><CircleHelp /></Button>
          <Button variant="ghost" size="icon" aria-label={chrome.settings.theme === 'dark' ? '라이트 모드로 전환' : '다크 모드로 전환'}
            title={chrome.settings.theme === 'dark' ? '라이트 모드' : '다크 모드'} onClick={chrome.toggleTheme}>
            {chrome.settings.theme === 'dark' ? <Sun /> : <Moon />}
          </Button>
          <Button variant="ghost" size="icon" aria-label="설정" title="설정" onClick={() => show({ kind: 'settings' })}><Settings2 /></Button>
        </div>
      </header>

      <aside id="workspace-explorer" className={`sidebar${chrome.settings.left.collapsed ? ' panel-collapsed' : ''}`} aria-label="프로젝트 및 테이블">
        <header className="panel-heading">
          <h2>탐색기</h2>
          <Button variant="ghost" size="icon" title={chrome.settings.left.collapsed ? '탐색기 펼치기' : '탐색기 접기'}
            aria-label={chrome.settings.left.collapsed ? '탐색기 펼치기' : '탐색기 접기'}
            aria-controls="explorer-body" aria-expanded={!chrome.settings.left.collapsed} onClick={() => chrome.toggle('left')}><PanelLeft /></Button>
        </header>
        <div id="explorer-body" className="explorer-body" hidden={chrome.settings.left.collapsed}>
        <div className="side-heading"><h3>프로젝트</h3><div className="section-actions">
          {project && <><Button variant="ghost" size="icon" aria-label="프로젝트 이름 변경" title="현재 프로젝트 이름 변경" onClick={() => show({ kind: 'rename', project })}><Pencil /></Button>
            <Button variant="ghost" size="icon" aria-label="프로젝트 삭제" title="현재 프로젝트 삭제" onClick={() => show({ kind: 'delete', project })}><Trash2 /></Button></>}
          <Button size="icon" variant="ghost" aria-label="새 프로젝트" title="새 프로젝트" onClick={() => show({ kind: 'create' })}><Plus /></Button>
          <Button size="icon" variant="ghost" aria-label="데이터베이스 가져오기" title="데이터베이스 가져오기" onClick={() => { if (mayNavigate()) setShowImport(true) }}><Upload /></Button>
        </div></div>
        {error && <p className="notice" role="alert">{error}</p>}
        <nav className="project-list" aria-label="프로젝트 목록">
          {projects.map(item => <button key={item.id} className={item.id === selected ? 'project active' : 'project'} aria-current={item.id === selected ? 'page' : undefined} onClick={() => select(item.id)}>
            <Folder size={14} /><span title={item.name}>{item.name}</span>
          </button>)}
          {!projects.length && <p className="muted side-empty">저장된 프로젝트가 없습니다.</p>}
        </nav>
        <div className="table-list"><div className="side-heading"><h3>테이블</h3><span className="section-count">{tables.length}</span></div>
          {project && <label className="table-search"><Search size={14} /><input type="search" aria-label="테이블 검색" placeholder="테이블 검색"
            value={search} onChange={event => setSearch(event.target.value)} /></label>}
          {!tables.length ? <p className="muted side-empty">표시할 테이블이 없습니다.</p> : !visibleTables.length &&
            <p className="muted side-empty">일치하는 테이블이 없습니다.</p>}
          <div className="table-scroll">{visibleTables.map(table => <button className={table.id === tableId ? 'project active' : 'project'} key={table.id}
            aria-pressed={table.id === tableId} onClick={() => { setTableId(table.id); setTab('ERD') }}>
            <Table2 size={14} /><span title={table.name}>{table.name}</span></button>)}</div>
        </div>
        </div>
      </aside>

      <div className="panel-separator" {...chrome.separator('left')} />
      <main className="main-panel">
        <div className="tabs" role="tablist" aria-label="데이터베이스 작업 영역">
          {tabs.map(({ name: item, icon: Icon }, index) => <button type="button" key={item} id={'tab-' + index}
            role="tab" aria-selected={tab === item} aria-controls="work-panel" tabIndex={tab === item ? 0 : -1}
            onClick={() => switchTab(item)} onKeyDown={event => {
              if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return
              event.preventDefault()
              const next = (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
              if (!mayNavigate()) return
              setTab(tabs[next].name)
              document.getElementById('tab-' + next)?.focus()
            }}><Icon size={16} />{item}</button>)}
        </div>
        <div className="canvas" id="work-panel" role="tabpanel" aria-labelledby={'tab-' + tabs.findIndex(item => item.name === tab)}>
          {project && tab === '진단' ? <div className="db-panel" key={project.id}>
            <DiagnosisPanel projectId={project.id} design={design} built={databaseState === 'built' || databaseState === 'outdated'}
              onTable={id => { setTableId(id); setTab('ERD') }} onChanged={() => refreshDesign(project.id)} />
          </div> : project && tab !== 'ERD' ? <div className="db-panel" key={project.id + tab}>
            {tab === 'SQL' && !!design?.tables.length && <DesignWorkspace design={design} projectId={project.id} />}
            <DatabaseWorkspace projectId={project.id} mode={tab === 'SQL' ? 'sql' : 'data'} refreshToken={turns}
              dummyBlocked={pending || deciding || loadingChat || manualDirty || awaitingConfirmation}
              dummyPending={turns.some(turn => turn.status === 'pending' && turn.message.startsWith('더미 데이터 생성 · '))}
              onGenerateDummy={(table, count, conditions) => {
                if (chrome.settings.right.collapsed) chrome.toggle('right')
                void send(undefined, undefined, '더미 데이터 생성 · 테이블: ' + table + ' · ' + count + '행' +
                  (conditions ? '\n조건: ' + conditions : ''))
              }}
              onDatabaseChange={() => { void refreshDatabase(project.id).catch(() => {}); setToast('실제 DB 상태를 갱신했습니다.') }} />
          </div> : project && design ?
            <ErdEditor key={project.id} design={design} projectId={project.id} tableId={tableId} select={setTableId}
              onImport={() => { if (mayNavigate()) setShowImport(project.id) }}
              blocked={pending || deciding || loadingChat || turns.some(turn => turn.work?.status === 'confirmation' && !turn.work.data_proposal)} databaseState={databaseState}
              onDirty={dirty => { setManualDirty(dirty); if (!dirty) setLeaveNotice(false) }}
              onSaved={(saved, message) => { setDesign(saved); setToast(message) }} />
            : <div className="empty-workspace">
            <span className="empty-icon">{tab === 'ERD' ? <GitFork size={23} /> : tab === 'SQL' ? <CodeXml size={23} /> : <Layers3 size={23} />}</span>
            <h1>{project ? '설계를 불러오는 중입니다' : '어떤 데이터베이스를 만들어 볼까요?'}</h1>
            {!project && <>
              <p>새 프로젝트를 만들거나 왼쪽에서 기존 프로젝트를 선택하세요.</p>
              <div className="start-actions">
                <Button onClick={() => show({ kind: 'create' })}><Plus /> 새 프로젝트</Button>
                <Button variant="outline" onClick={() => setShowImport(true)}><Upload /> 데이터베이스 가져오기</Button>
              </div>
            </>}
          </div>}
        </div>
      </main>

      <div className="panel-separator" {...chrome.separator('right')} />
      <aside id="workspace-assistant" className={`chat${chrome.settings.right.collapsed ? ' panel-collapsed' : ''}`} aria-label="DBT AI Assistant">
        <header className="panel-heading chat-header"><h2><DbtAvatar size={17} /> <span>DBT Assistant</span></h2>
          <Button variant="ghost" size="icon" title={chrome.settings.right.collapsed ? 'AI 패널 펼치기' : 'AI 패널 접기'}
            aria-label={chrome.settings.right.collapsed ? 'AI 패널 펼치기' : 'AI 패널 접기'} aria-controls="assistant-body"
            aria-expanded={!chrome.settings.right.collapsed} onClick={() => chrome.toggle('right')}><PanelRight /></Button>
        </header>
        <div id="assistant-body" className="assistant-body" hidden={chrome.settings.right.collapsed}>
        <div className="transcript" aria-live="polite" ref={transcript}>
          {loadingChat && <p className="muted">대화를 불러오는 중…</p>}
          {!turns.length && !loadingChat && <div className="chat-empty">
            <DbtAvatar size={22} />
            <h3>{emptyChat.title}</h3>
            {emptyChat.description && <p className="muted">{emptyChat.description}</p>}
            {!!emptyChat.examples.length && <div className="examples">{emptyChat.examples.map(example => <Button key={example} size="default" variant="outline"
              onClick={() => {
                setDraft(emptyChatMode === 'new' ? example + '용 데이터베이스를 구상하고 있어요.' : example)
                composer.current?.focus()
              }}>{example}</Button>)}</div>}
          </div>}
          {turns.map(turn => <div key={turn.request_id} className="turn">
            <p className="user-text">{turn.message}</p>
            {turn.reply && <div className="reply"><DbtAvatar />
              <div className="reply-content"><div className="reply-author">DBT</div>
                <Suspense fallback={<p>{turn.reply}</p>}><AssistantMessage text={turn.reply} /></Suspense>
              </div>
            </div>}
            {turn.status === 'pending' && <p className="muted pending-status" role="status"><DbtAvatar />
              <span className="pending-dots" aria-hidden="true"><i /><i /><i /></span>DBT가 요청을 처리 중…</p>}
            {turn.work?.analysis && <AnalysisCard analysis={turn.work.analysis} disabled={manualDirty || pending || loadingChat || awaitingConfirmation}
              onCancel={() => void cancelAnalysis(turn)}
              onResolve={message => void send(undefined, { message, requestId: turn.request_id })} />}
            {turn.work && turn.work.status !== 'analysis' && <section className="tool-result" data-status={turn.work.status} aria-label="도구 실행 결과">
              <strong><ResultIcon status={turn.work.status} />{turn.work.data_proposal ?
                { applied: '데이터 변경 적용 완료', confirmation: '데이터 변경 확인 필요', cancelled: '데이터 변경 취소됨', failed: '데이터 변경 실패' }[turn.work.status] :
                turn.work.data_events?.length ? '실제 DB 실행 결과' :
                { applied: '설계 변경 적용 완료', confirmation: '설계 변경 확인 필요', cancelled: '설계 변경 취소됨', failed: '도구 검증 실패' }[turn.work.status]}</strong>
              {!!turn.work.changes?.length && <>
                {turn.work.status === 'applied' && <ul className="changes-summary">{changeCounts(turn.work.changes).map(item => <li key={item}>{item}</li>)}</ul>}
                <details open={turn.work.status === 'confirmation'}><summary>변경 내역 {turn.work.changes.length}건</summary>
                  <ul>{turn.work.changes.map((change, index) => <li key={index}>{change}</li>)}</ul>
                </details>
              </>}
              {!!turn.work.errors?.length && <ul>{turn.work.errors.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
              {turn.work.data_events?.map((event, index) => event.tool === 'query_database' ?
                <ResultGrid key={index} result={event.result} /> : <p key={index}>실제 DB 구축 완료 · 설계 버전 {event.result.built_version}</p>)}
              {turn.work.data_proposal && <details open={turn.work.status === 'confirmation'}>
                <summary>변경 대상 및 입력값</summary>
                {turn.work.data_proposal.kind === 'batch' && <>
                  <p>{turn.work.data_proposal.payload.synthetic ? '가상 테스트 데이터 · ' : ''}
                    일괄 작업 {turn.work.data_proposal.preview.matched}행</p>
                  {turn.work.data_proposal.payload.inserts?.map((group, index) => <section key={index}>
                    <strong>{group.table} · {group.rows.length}행 추가</strong>
                    <ResultGrid result={{ columns: group.columns, rows: group.rows, truncated: false }} />
                  </section>)}
                  {turn.work.data_proposal.payload.matching && <details>
                    <summary>미리 확인한 대상 기본키</summary>
                    <pre className="db-payload">{JSON.stringify(turn.work.data_proposal.preview.targets, null, 2)}</pre>
                  </details>}
                </>}
                {!(turn.work.data_proposal.kind === 'batch' && turn.work.data_proposal.payload.inserts?.length) &&
                  <pre className="db-payload">{JSON.stringify(turn.work.data_proposal.payload, null, 2)}</pre>}
                <p>{turn.work.data_outcome?.changed !== undefined ? `변경된 행 ${turn.work.data_outcome.changed}개` :
                  `예상 변경 ${turn.work.data_proposal.preview.changed}행`}</p>
              </details>}
              {turn.work.status === 'confirmation' && <>
                <p>{turn.work.risks?.join(' · ')}</p>
                <div className="proposal-actions">
                  <Button variant="outline" disabled={deciding || manualDirty} onClick={() => void decide(turn, false)}>변경 취소</Button>
                  <Button variant={turn.work.risks?.length ? 'destructive' : 'default'}
                    disabled={deciding || manualDirty} onClick={() => void decide(turn, true)}>변경 적용</Button>
                </div>
              </>}
            </section>}
            {turn.status === 'failed' && (turn === last ? <Button variant="outline" onClick={() => void send(turn)}><RotateCcw /> 답변 재시도</Button>
              : <p className="muted">답변을 받지 못했습니다.</p>)}
          </div>)}
        </div>
        {manualDirty && <p className="chat-notice muted" role="status">AI 요청을 보내려면 수동 편집을 먼저 저장하거나 취소하세요.</p>}
        {chatError && <div className="chat-notice notice" role="alert">{chatError}</div>}
        <form className="composer" onSubmit={event => { event.preventDefault(); void send() }}>
          <textarea ref={composer} aria-label="DBT에게 보낼 메시지" value={draft} rows={2} disabled={!project || loadingChat || manualDirty}
            onChange={event => setDraft(event.target.value)} placeholder="DBT에게 메시지 보내기"
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                void send()
              }
            }} />
          <Button type="submit" size="icon" aria-label="메시지 보내기" disabled={manualDirty || !project || !draft.trim() || pending || awaitingConfirmation || loadingChat}><ArrowUp /></Button>
        </form>
        </div>
      </aside>

      {showImport && <DatabaseImport destinationId={typeof showImport === 'string' ? showImport : undefined}
        close={() => setShowImport(false)} openProject={item => {
        if (typeof showImport === 'string') {
          void Promise.all([refreshDesign(item.id), refreshDatabase(item.id)])
            .catch(reason => { if (active.current === item.id) setError(errorText(reason)) })
        } else {
          setProjects(items => [item, ...items.filter(row => row.id !== item.id)])
          select(item.id)
        }
        setTab('ERD')
        setShowImport(false)
      }} />}
      {showGuide && <GuideDialog onDismiss={() => {
        setShowGuide(false)
        requestAnimationFrame(() => guideHelp.current?.focus())
      }} />}

      {leaveNotice && <div role="alert" className="workspace-toast">화면을 이동하려면 ERD 편집을 먼저 저장하거나 취소하세요.
        <Button size="icon" variant="ghost" aria-label="안내 닫기" onClick={() => setLeaveNotice(false)}><X /></Button>
      </div>}
      {toast && <div role="status" className="workspace-toast"><CheckCircle2 size={16} />{toast}
        <Button variant="ghost" size="icon" aria-label="알림 닫기" onClick={() => setToast('')}><X /></Button>
      </div>}
      {dialog && <dialog ref={modal} aria-labelledby="dialog-title" onCancel={event => { event.preventDefault(); if (!saving) setDialog(null) }}>
        <form onSubmit={saveProject}>
          <div className="dialog-header"><h2 id="dialog-title">{{ create: '새 프로젝트', rename: '프로젝트 이름 변경', delete: '프로젝트 삭제', settings: '설정' }[dialog.kind]}</h2>
            <Button variant="ghost" size="icon" aria-label="닫기" disabled={saving} onClick={() => setDialog(null)}><X /></Button></div>
          {dialog.kind === 'settings' ? <div className="settings">
            <p>백엔드 연결 <strong>{health ? '연결됨' : '확인할 수 없음'}</strong></p>
            <p>OpenAI API 키 <strong>{health ? (health.ai_configured ? '설정됨' : '미설정') : '확인할 수 없음'}</strong></p>
            {health && <p>모델 <strong>{health.model}</strong></p>}
          </div> : <>
            {dialog.kind === 'delete' ? <p>‘{dialog.project.name}’ 프로젝트와 저장된 대화를 삭제할까요?</p>
              : <label className="name-field">프로젝트 이름<input autoFocus value={name} maxLength={80} required onChange={event => setName(event.target.value)} /></label>}
            {dialogError && <p className="notice" role="alert">{dialogError}</p>}
            <div className="dialog-actions"><Button variant="outline" disabled={saving} onClick={() => setDialog(null)}>취소</Button>
              <Button type="submit" variant={dialog.kind === 'delete' ? 'destructive' : 'default'} disabled={saving || (dialog.kind !== 'delete' && !name.trim())}>
                {saving ? '처리 중…' : dialog.kind === 'delete' ? '프로젝트 삭제' : '저장'}</Button></div>
          </>}
        </form>
      </dialog>}
    </div>
  )
}
