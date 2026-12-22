import { useState } from 'react'
import { useStepGuard } from '../../context/stepGuardContext'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import editableCheckIcon from '../../../assets/editable-check-icon.svg'
import lockedIcon from '../../../assets/locked-icon.svg'
import type { DesignDocumentData } from '../../../types/designDocument'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import { MOCK_DESIGN_DOCUMENT } from './designDocument.mock'
import './DesignPage.css'

// 목차(toc)의 id와 같은 이름으로 절에 앵커를 단다 — 오른쪽 목차를 누르면 그 절로 이동한다.
const sectionAnchor = (tocId: string) => `design-${tocId}`

// 편집 기능은 아직 없다 — 눌러도 아무 일이 없는 버튼처럼 보이지 않게 막고 이유를 글자로 보인다.
function EditButtonPlaceholder() {
  return (
    <button type="button" className="ps-design-edit-button" disabled title="설계서 편집은 아직 준비 중이에요">
      수정(준비 중)
    </button>
  )
}

function DesignDocument({ data, isExample, rawDesign }: { data: DesignDocumentData; isExample: boolean; rawDesign?: string }) {
  const [showRaw, setShowRaw] = useState(false)
  return (
    <div className="ps-design-doc">
      <div className="ps-design-doc-meta">
        <div className="ps-design-doc-badges">
          <span className="ps-design-badge" style={{ background: '#ecebfd' }}>
            02 · 설계서
          </span>
          <span className="ps-design-badge" style={{ background: '#fbe8c6' }}>
            {data.reviewStatusLabel}
          </span>
        </div>
        <h2 className="ps-design-doc-title">{data.title}</h2>
        <p className="ps-design-doc-sub">
          작성 {data.authoredBy} / 작성일 {data.createdAtLabel} / 판 초안 {data.draftVersion} / 책임자{' '}
          {data.operations.owner ?? '미정'}
        </p>
        {isExample && (
          <p className="ps-design-doc-note">화면 구성 시안 · 아직 실제 분석 전이에요(예시 설계서)</p>
        )}
      </div>
      <div className="ps-design-divider" />

      <section className="ps-design-section" id={sectionAnchor('summary')}>
        <h3 className="ps-design-section-title">1. 요약</h3>
        <p className="ps-design-text">{data.summary.description}</p>
        <div className="ps-design-summary-cards">
          {data.summary.cards.map((card) => (
            <div className="ps-design-summary-card" key={card.label}>
              <p className="ps-design-summary-label">{card.label}</p>
              <p className="ps-design-summary-value">{card.value}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="ps-design-section" id={sectionAnchor('analysis')}>
        <h3 className="ps-design-section-title">2. 분석 근거</h3>
        <p className="ps-design-text">{data.analysis.description}</p>
        <div className="ps-design-table ps-design-table--analysis">
          <div className="ps-design-table-row ps-design-table-row--head">
            <span>항목</span>
            <span>판단</span>
            <span>근거</span>
          </div>
          {data.analysis.rows.map((row) => (
            <div className="ps-design-table-row" key={row.item}>
              <span className="ps-design-table-strong">{row.item}</span>
              <span data-label="판단">{row.judgment}</span>
              <span data-label="근거">{row.basis}</span>
            </div>
          ))}
        </div>
      </section>

      <section className="ps-design-section" id={sectionAnchor('resources')}>
        <div className="ps-design-section-header">
          <h3 className="ps-design-section-title">3. 구성</h3>
          <EditButtonPlaceholder />
        </div>
        <div className="ps-design-table ps-design-table--resources">
          <div className="ps-design-table-row ps-design-table-row--head">
            <span>자원</span>
            <span>사양</span>
            <span>왜 필요한가</span>
            <span>표시</span>
          </div>
          {data.resources.rows.map((row) => (
            <div className="ps-design-table-row" key={row.name}>
              <span className="ps-design-table-strong">{row.name}</span>
              <span data-label="사양">{row.spec}</span>
              <span data-label="왜 필요한가">{row.reason}</span>
              <span data-label="표시">
                <img
                  src={row.locked ? lockedIcon : editableCheckIcon}
                  alt={row.locked ? '고정' : '변경 가능'}
                  className="ps-design-table-icon"
                />
              </span>
            </div>
          ))}
        </div>
        <div className="ps-design-legend">
          <img src={lockedIcon} alt="" className="ps-design-table-icon" />
          <span>고정: IAM 역할이 이 값만 허용해서 바꿀 수 없어요</span>
          <span>·</span>
          <img src={editableCheckIcon} alt="" className="ps-design-table-icon" />
          <span>바꿀 수 있어요</span>
        </div>
        {rawDesign ? (
          <>
            <button
              type="button"
              className="ps-design-json-link"
              aria-expanded={showRaw}
              aria-controls="design-raw-json"
              onClick={() => setShowRaw((value) => !value)}
            >
              {showRaw ? '설계서 원문(JSON) 접기' : '설계서 원문(JSON) 보기'}
            </button>
            {showRaw && (
              <pre className="ps-design-json-raw" id="design-raw-json">
                {rawDesign}
              </pre>
            )}
          </>
        ) : (
          <p className="ps-design-json-unavailable">
            <button type="button" className="ps-design-json-link" disabled>
              설계서 원문(JSON) 보기
            </button>{' '}
            · 프로젝트를 분석하면 볼 수 있어요(지금은 예시 설계서)
          </p>
        )}
      </section>

      <section className="ps-design-section" id={sectionAnchor('security')}>
        <h3 className="ps-design-section-title">4. 보안 · 접속</h3>
        <ul className="ps-design-list">
          {data.security.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      </section>

      <section className="ps-design-section" id={sectionAnchor('operations')}>
        <div className="ps-design-section-header">
          <h3 className="ps-design-section-title">5. 운영 정보</h3>
          <EditButtonPlaceholder />
        </div>
        <div className="ps-design-kv-table">
          <div className="ps-design-kv-row">
            <span className="ps-design-kv-label">책임자</span>
            {data.operations.owner ? (
              <span>{data.operations.owner}</span>
            ) : (
              <span className="ps-design-badge" style={{ background: '#fbe8c6' }}>
                미정
              </span>
            )}
          </div>
          <div className="ps-design-kv-row">
            <span className="ps-design-kv-label">용도</span>
            <span>{data.operations.purpose}</span>
          </div>
          <div className="ps-design-kv-row">
            <span className="ps-design-kv-label">사용 기간</span>
            <span>{data.operations.usagePeriod}</span>
          </div>
          <div className="ps-design-kv-row">
            <span className="ps-design-kv-label">예상 비용</span>
            <span>{data.operations.estimatedCost}</span>
          </div>
        </div>
      </section>
    </div>
  )
}

// 실행 권한(IAM 역할)은 정해진 시작용 역할 하나 — 서버가 설계를 준비하며 만든 템플릿을 내려받아 AWS 콘솔에서 스택으로 만든다.
// 예전의 「템플릿으로 설정 / 직접 설정」 카드는 누르면 선택 표시만 바뀌고 아무 데도 가지 않았다(2026-12-04 소유자 지적).
// 직접 설정은 없앴다 — 손으로 만든 역할은 연결 확인(저장소 정책과 본문 동일·다른 정책 없음, D-094)을 통과하지 못한다.
function StartTemplateSetup({ template, error, isExample }: { template: DesignDocumentData['startTemplate']; error?: string | null; isExample: boolean }) {
  const unavailable = template
    ? null
    : isExample
      ? '시작 화면에서 프로젝트를 분석해 설계를 준비하면 서버가 템플릿을 만들어요.'
      : `서버가 템플릿을 만들지 못했어요${error ? `(${error})` : ''}. 저장소의 정책 파일·생성기가 어긋났을 수 있어요 — 저장소를 고친 뒤 설계를 다시 준비해 주세요. 그 전에는 스택을 만들지 마세요.`
  return (
    <div className="ps-design-decision" id={sectionAnchor('iam')}>
      <div className="ps-design-decision-header">
        <p className="ps-design-decision-title">처음 한 번 · 사람이 할 일</p>
        <p className="ps-design-decision-step">설계서 다음 단계</p>
      </div>
      <h3 className="ps-design-decision-question">실행 권한(IAM 역할)은 템플릿으로 만들어요</h3>
      <p className="ps-design-text">
        CPC는 정해진 시작용 역할 하나만 써요(전체 권한 AdministratorAccess는 쓰지 않아요). 템플릿은 프로젝트마다 같아요 — 실행 권한 범위가
        서버 1대와 접속용 자원으로 정해져 있어서예요. 관리자 CLI 키는 필요 없고, AWS 콘솔에 관리자로 한 번 로그인하면 돼요(약 2분).
      </p>
      {template ? (
        <>
          <ol className="ps-design-template-steps">
            <li>
              먼저 IAM 사용자 <code>sg-tester</code>와 그 사용자의 MFA 장치가 있어야 해요 — 템플릿은 이 둘을 만들지 않아요(없으면 스택이 실패해요).{' '}
              <a href={template.testerConsoleUrl} target="_blank" rel="noopener noreferrer">
                IAM 사용자 화면 ↗
              </a>
            </li>
            <li>
              <a className="ps-design-template-button" href={template.downloadUrl} download={template.filename}>
                템플릿 내려받기
              </a>{' '}
              <span className="ps-design-template-meta">
                {template.filename} · SHA-256 {template.sha256.slice(0, 12)}…
              </span>
            </li>
            <li>
              <a className="ps-design-template-button ps-design-template-button--secondary" href={template.consoleUrl} target="_blank" rel="noopener noreferrer">
                AWS 콘솔에서 스택 만들기 ↗
              </a>
            </li>
            <li>「템플릿 파일 업로드」에 내려받은 파일을 올리고, 스택 이름 <code>{template.stackName}</code>, 마지막 화면의 IAM 리소스 생성 확인란에 체크해요.</li>
            <li>배포 단계의 AWS 연결에서 「이 역할로 연결(확인)」을 누르면 CPC가 읽기만 해서 확인해요.</li>
          </ol>
        </>
      ) : (
        <p className="ps-design-text">{unavailable}</p>
      )}
    </div>
  )
}

function DesignRail({ data, isExample, onNavigate }: { data: DesignDocumentData; isExample: boolean; onNavigate?: (step: StepKey) => void }) {
  // 실제 분석으로 만든 설계서이고 게이트가 통과시켰을 때만 배포로 넘어간다(예시·보류·거부는 이유를 보여 준다).
  // 조건은 사이드바와 같은 함수(lib/stepGuard)에서 오고, 화면 단독(App 밖)일 때만 아래 지역 조건을 쓴다.
  const guarded = useStepGuard()('deploy')
  const blocked = guarded ?? (isExample
    ? '시작 화면에서 프로젝트를 분석하면 그 설계서로 넘어갈 수 있어요.'
    : data.gate.verdict !== 'allow'
      ? `게이트가 통과시키지 않았어요 · ${data.gate.message}`
      : null)
  return (
    <aside className="ps-design-rail">
      <nav className="ps-design-toc" aria-label="설계서 목차">
        {data.toc.map((item) => (
          <a
            className="ps-design-toc-row ps-design-toc-link"
            key={item.id}
            href={`#${sectionAnchor(item.id)}`}
            onClick={(event) => {
              // 주소(해시)는 바꾸지 않고 그 절로만 부드럽게 옮긴다 — 이 앱은 주소로 화면을 나누지 않는다
              const target = document.getElementById(sectionAnchor(item.id))
              if (!target) return
              event.preventDefault()
              target.scrollIntoView({ behavior: 'smooth', block: 'start' })
            }}
          >
            <span>{item.label}</span>
            <span
              className="ps-design-badge"
              style={{ background: item.status === 'done' ? '#e7f5ef' : '#fbe8c6' }}
            >
              {item.status === 'done' ? '✓' : '?'}
            </span>
          </a>
        ))}
      </nav>
      <div className="ps-design-gate">
        <p className="ps-design-gate-title">게이트 미리 판정</p>
        <p className="ps-design-gate-text">{data.gate.message}</p>
      </div>
      <div className="ps-design-todo">
        <p className="ps-design-todo-title">할 일 {data.todo.remainingCount}개 남음</p>
        <p className="ps-design-text">{data.todo.message}</p>
        <button type="button" className="ps-design-confirm-button" disabled={Boolean(blocked)} onClick={() => onNavigate?.('deploy')}>
          이 설계서로 배포 준비 →
        </button>
        {blocked && <p className="ps-design-text">{blocked}</p>}
      </div>
    </aside>
  )
}

type DesignPageProps = {
  data?: DesignDocumentData
  isExample?: boolean
  rawDesign?: string // 서버가 분석으로 만든 설계서 원문(JSON 문자열). 예시 설계서일 때는 없다
  exampleUnavailable?: string // 예시를 보이면 안 되는 모드에서, 설계서 대신 보일 안내
  onNavigate?: (step: StepKey) => void
}

export default function DesignPage({ data = MOCK_DESIGN_DOCUMENT, isExample = true, rawDesign, exampleUnavailable, onNavigate }: DesignPageProps) {
  if (exampleUnavailable) {
    return (
      <AppLayout activeStep="design" onSelectStep={onNavigate}>
        <div className="ps-design-doc">
          <h2 className="ps-design-doc-title">설계서</h2>
          <p className="ps-design-doc-note">{exampleUnavailable}</p>
        </div>
      </AppLayout>
    )
  }
  return (
    <AppLayout
      activeStep="design"
      completedSteps={['start']}
      activeStepSubtitle="할 일 2"
      onSelectStep={onNavigate}
    >
      <div className="ps-design-layout">
        <div className="ps-design-main">
          <DesignDocument data={data} isExample={isExample} rawDesign={rawDesign} />
          <StartTemplateSetup template={data.startTemplate} error={data.startTemplateError} isExample={isExample} />
        </div>
        <DesignRail data={data} isExample={isExample} onNavigate={onNavigate} />
      </div>
    </AppLayout>
  )
}
