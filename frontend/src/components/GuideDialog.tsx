import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import {
  ArrowLeft, ArrowRight, Check, ChevronRight, Code2, Database,
  FileDown, FolderPlus, GitBranch, MessageSquare, PencilLine,
  Play, Plus, ShieldCheck, Table2, X,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import './guide.css'

const storageKey = 'chatdbt-v2.hide-guide'

export function isGuideHidden() {
  try {
    return localStorage.getItem(storageKey) === 'true'
  } catch {
    return false
  }
}

const cards = [
  {
    category: 'Welcome',
    title: ['데이터베이스,', '이제 대화로 시작하세요.'],
    description: ['설계부터 구축, 관리까지.', 'ChatDBT와 함께하는 데이터베이스 작업 공간.'],
  },
  {
    category: 'Design',
    title: ['생각을 데이터베이스로.'],
    description: ['관리하고 싶은 데이터를 설명해 보세요.', 'DBT가 테이블과 관계를 설계하고 ERD와 SQL을 생성해요.'],
    note: 'ERD 탭에서 AI 없이 설계를 직접 편집할 수도 있어요.',
  },
  {
    category: 'Build',
    title: ['설계에서 실제 데이터베이스로.'],
    description: ['설계한 구조를 실제 SQLite 데이터베이스로 구축하고,', '파일로 내려받을 수 있어요.'],
    note: '구축 후에도 컬럼 추가 등 지원되는 구조 변경을 적용할 수 있어요.',
  },
  {
    category: 'Manage',
    title: ['데이터 관리도 대화하듯이.'],
    description: ['데이터 등록, 수정, 삭제부터 가상 데이터 생성까지.', 'AI가 제안한 변경은 미리 확인한 후 실행해요.'],
    note: 'AI에게 일괄 처리를 요청하거나 데이터 탭에서 직접 편집할 수 있어요.',
  },
  {
    category: 'Explore',
    title: ['데이터에게 질문해 보세요.'],
    description: ['복잡한 SQL을 작성하지 않아도 괜찮아요.', '궁금한 내용을 물어보면 실제 데이터를 조회해 드려요.'],
    note: 'SQL 탭에서는 쿼리를 직접 작성하고 실행할 수 있어요.',
  },
  {
    category: 'Get started',
    title: ['당신의 첫 데이터베이스를', '만들어 보세요.'],
    description: ['새로운 프로젝트를 만들고 DBT에게 말을 걸어 보세요.', '직접 설계하거나 AI의 도움을 받는 것은 언제든 자유롭게 선택할 수 있어요.'],
  },
]

function Brand({ small = false }: { small?: boolean }) {
  return <span className={small ? 'guide-brand-mark guide-brand-small' : 'guide-brand-mark'}>
    <Database aria-hidden="true" strokeWidth={1.6} />
  </span>
}

function MiniTable({ name, columns }: { name: string; columns: { name: string; key?: string }[] }) {
  return <div className="guide-mini-table">
    <strong><Table2 size={12} />{name}</strong>
    {columns.map(column => <div key={column.name}><span>{column.name}</span>{column.key && <small>{column.key}</small>}</div>)}
  </div>
}

function Board({ children, label, variant }: { children: ReactNode; label: string; variant: string }) {
  return <div className={`guide-board guide-board-${variant}`} role="img" aria-label={label}>
    <div className="guide-board-content" aria-hidden="true">{children}</div>
  </div>
}

function WelcomeVisual() {
  return <Board variant="welcome" label="자연어 메시지, ERD, 실제 DB, 데이터 테이블이 ChatDBT에 연결됩니다.">
    <div className="guide-orbit guide-reveal">
      <div className="guide-orbit-item"><MessageSquare /><span>자연어 메시지</span></div>
      <div className="guide-orbit-item"><GitBranch /><span>ERD 설계</span></div>
    </div>
    <span className="guide-bridge guide-reveal guide-delay-one" />
    <div className="guide-orbit-core guide-reveal guide-delay-one"><Brand /><strong>ChatDBT</strong></div>
    <span className="guide-bridge guide-reveal guide-delay-two" />
    <div className="guide-orbit guide-reveal guide-delay-three">
      <div className="guide-orbit-item"><Database /><span>SQLite 구축</span></div>
      <div className="guide-orbit-item"><Table2 /><span>데이터 관리</span></div>
    </div>
  </Board>
}

function DesignVisual() {
  return <Board variant="design" label="예시. 학생 출석부를 만들고 싶어요라는 요청으로 students와 attendance가 설계되고 학생 ID가 외래키로 연결됩니다.">
    <div className="guide-example-message guide-reveal"><MessageSquare size={15} />학생 출석부를 만들고 싶어요.</div>
    <ArrowRight className="guide-flow-arrow guide-reveal guide-delay-one" />
    <div className="guide-erd-sample">
      <div className="guide-reveal guide-delay-one"><MiniTable name="students" columns={[{ name: 'id', key: 'PK' }, { name: 'name' }]} /></div>
      <span className="guide-relation guide-reveal guide-delay-three" />
      <div className="guide-reveal guide-delay-two"><MiniTable name="attendance" columns={[{ name: 'student_id', key: 'FK' }, { name: 'date' }]} /></div>
    </div>
  </Board>
}

function BuildVisual() {
  return <Board variant="build" label="예시. 테이블과 관계를 담은 설계 초안을 실제 SQLite 데이터베이스로 구축한 후 .db 파일로 내려받습니다.">
    <div className="guide-flow-tile guide-reveal"><GitBranch /><strong>설계 초안</strong><small>테이블과 관계</small></div>
    <ChevronRight className="guide-flow-arrow guide-reveal guide-delay-one" />
    <div className="guide-flow-tile guide-tile-accent guide-reveal guide-delay-one"><Database /><strong>실제 SQLite DB</strong><small><Check size={12} /> 구축 완료</small></div>
    <ChevronRight className="guide-flow-arrow guide-reveal guide-delay-two" />
    <div className="guide-flow-tile guide-reveal guide-delay-three"><FileDown /><strong>.db 다운로드</strong><small>SQLite 파일</small></div>
  </Board>
}

function ManageVisual() {
  return <Board variant="manage" label="예시. 데이터 그리드의 새 행 한 개를 변경 미리보기에서 확인하고 사용자 승인 후 적용합니다.">
    <div className="guide-sample-grid guide-reveal">
      <strong><Table2 size={13} /> 학생 목록</strong>
      <div><span>ID</span><span>이름</span><span>학급</span></div>
      <div><span>01</span><span>김하늘</span><span>1반</span></div>
      <div className="guide-new-row guide-reveal guide-delay-one"><span>02</span><span>이지우</span><span>1반</span><Plus size={13} /></div>
    </div>
    <ArrowRight className="guide-flow-arrow guide-reveal guide-delay-two" />
    <div className="guide-preview-tile guide-reveal guide-delay-two">
      <strong><ShieldCheck size={14} /> 변경 미리보기</strong>
      <span>학생 데이터 1행 추가</span>
      <small className="guide-reveal guide-delay-three"><Check size={13} /> 사용자 확인 후 적용</small>
    </div>
  </Board>
}

function ExploreVisual() {
  return <Board variant="explore" label="예시. 이번 달 출석률 질문으로 실제 SQL 집계가 실행되고 20회 중 19회 출석, 출석률 95퍼센트가 표시됩니다.">
    <div className="guide-query-sample">
      <div className="guide-example-message guide-reveal"><MessageSquare size={14} />이번 달 출석률이 어떻게 돼?</div>
      <div className="guide-query-code guide-reveal guide-delay-one"><Code2 size={14} /> <code>SELECT AVG(present) …</code></div>
    </div>
    <ArrowRight className="guide-flow-arrow guide-reveal guide-delay-two" />
    <div className="guide-query-result guide-reveal guide-delay-three">
      <span><Table2 size={13} /> 조회 결과</span><strong>95<small>%</small></strong><span>20회 중 19회 출석</span>
    </div>
  </Board>
}

function StartVisual() {
  return <Board variant="start" label="새 프로젝트를 만든 뒤 직접 설계하거나 DBT에게 요청할 수 있습니다.">
    <div className="guide-start-path guide-reveal"><FolderPlus /><span>새 프로젝트</span></div>
    <span className="guide-bridge guide-reveal guide-delay-one" />
    <div className="guide-orbit-core guide-reveal guide-delay-one"><Brand /><strong>ChatDBT</strong></div>
    <span className="guide-bridge guide-reveal guide-delay-two" />
    <div className="guide-start-options guide-reveal guide-delay-two">
      <span><PencilLine size={14} />직접 설계</span>
      <span><MessageSquare size={14} />DBT와 대화</span>
    </div>
  </Board>
}

const visuals = [WelcomeVisual, DesignVisual, BuildVisual, ManageVisual, ExploreVisual, StartVisual]

export function GuideDialog({ onDismiss }: { onDismiss: () => void }) {
  const [index, setIndex] = useState(0)
  const [savedHidden] = useState(isGuideHidden)
  const [hidden, setHidden] = useState(savedHidden)
  const dialog = useRef<HTMLDialogElement>(null)
  const close = useRef<HTMLButtonElement>(null)
  const card = cards[index]
  const Visual = visuals[index]
  const last = index === cards.length - 1

  useEffect(() => {
    const modal = dialog.current
    if (!modal) return
    modal.showModal()
    close.current?.focus()
    return () => { modal.close() }
  }, [])

  function dismiss() {
    if (savedHidden !== hidden) {
      try {
        if (hidden) localStorage.setItem(storageKey, 'true')
        else localStorage.removeItem(storageKey)
      } catch {
        // The guide can still close if browser storage is unavailable.
      }
    }
    onDismiss()
  }

  function navigate(offset: number) {
    setIndex(current => Math.min(cards.length - 1, Math.max(0, current + offset)))
  }

  function keyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.altKey || event.ctrlKey || event.metaKey) return
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    navigate(event.key === 'ArrowRight' ? 1 : -1)
  }

  return <dialog ref={dialog} className="guide-dialog" aria-labelledby="guide-heading"
    onKeyDown={keyDown} onCancel={event => { event.preventDefault(); dismiss() }}>
    <header className="guide-header">
      <span><Brand small /> ChatDBT 사용 가이드</span>
      <button ref={close} type="button" className="guide-x" aria-label="사용 가이드 닫기" onClick={dismiss}><X size={19} /></button>
    </header>
    <div className="guide-body" aria-live="polite">
      <section key={index} className="guide-slide">
        <div className="guide-copy">
          <span className="guide-category">{card.category}</span>
          <h2 id="guide-heading">{card.title.map(line => <span key={line}>{line}</span>)}</h2>
          <p>{card.description.map(line => <span key={line}>{line}</span>)}</p>
        </div>
        <Visual />
        {card.note && <p className="guide-note">{card.note}</p>}
      </section>
    </div>
    <footer className="guide-footer">
      <nav className="guide-nav" aria-label="사용 가이드 카드 이동">
        <Button variant="outline" onClick={() => navigate(-1)} disabled={index === 0}><ArrowLeft /> 이전</Button>
        <div className="guide-dots">
          {cards.map((item, page) => <button type="button" key={item.category} aria-label={`${page + 1}번 카드: ${item.category}`}
            aria-current={index === page ? 'step' : undefined} onClick={() => setIndex(page)}><span /></button>)}
        </div>
        <Button className={last ? 'guide-start-button' : undefined} onClick={last ? dismiss : () => navigate(1)}>
          {last ? <>시작하기 <Play size={13} /></> : <>다음 <ArrowRight /></>}
        </Button>
      </nav>
      <div className="guide-preferences">
        <label><input type="checkbox" checked={hidden} onChange={event => setHidden(event.target.checked)} /> 다시 보지 않기</label>
        <Button variant="ghost" onClick={dismiss}>닫기</Button>
      </div>
    </footer>
  </dialog>
}
