import { useState } from 'react'
import { useStepGuard } from '../../context/stepGuardContext'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import editableCheckIcon from '../../assets/editable-check-icon.svg'
import lockedIcon from '../../assets/locked-icon.svg'
import type { DesignDocumentData, IamOptionId } from '../../types/designDocument'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import { MOCK_DESIGN_DOCUMENT } from './designDocument.mock'
import './DesignPage.css'

function DesignDocument({ data, isExample }: { data: DesignDocumentData; isExample: boolean }) {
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

      <section className="ps-design-section">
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

      <section className="ps-design-section">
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
              <span>{row.judgment}</span>
              <span>{row.basis}</span>
            </div>
          ))}
        </div>
      </section>

      <section className="ps-design-section">
        <div className="ps-design-section-header">
          <h3 className="ps-design-section-title">3. 구성</h3>
          <button type="button" className="ps-design-edit-button">
            수정
          </button>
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
              <span>{row.spec}</span>
              <span>{row.reason}</span>
              <span>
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
        <button type="button" className="ps-design-json-link">
          설계서 원문(JSON) 보기
        </button>
      </section>

      <section className="ps-design-section">
        <h3 className="ps-design-section-title">4. 보안 · 접속</h3>
        <ul className="ps-design-list">
          {data.security.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      </section>

      <section className="ps-design-section">
        <div className="ps-design-section-header">
          <h3 className="ps-design-section-title">5. 운영 정보</h3>
          <button type="button" className="ps-design-edit-button">
            수정
          </button>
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

function IamDecision({
  options,
  selected,
  onSelect,
}: {
  options: DesignDocumentData['iamOptions']
  selected: IamOptionId
  onSelect: (option: IamOptionId) => void
}) {
  return (
    <div className="ps-design-decision">
      <div className="ps-design-decision-header">
        <p className="ps-design-decision-title">사용자 결정 필요</p>
        <p className="ps-design-decision-step">설계서 다음 단계</p>
      </div>
      <h3 className="ps-design-decision-question">실행 권한(IAM 역할)은 어떻게 만들까요?</h3>
      <p className="ps-design-text">
        위 설계서대로 자원을 만들 수 있는 IAM Role이 필요해요. 전체 권한(AdministratorAccess)은
        쓰지 않아요.
      </p>
      <div className="ps-design-decision-options">
        {options.map((option) => (
          <button
            key={option.id}
            type="button"
            className={`ps-design-decision-option${selected === option.id ? ' ps-design-decision-option--selected' : ''}`}
            onClick={() => onSelect(option.id)}
          >
            <div className="ps-design-decision-option-title">
              <span>{option.title}</span>
              {option.recommended && (
                <span className="ps-design-badge" style={{ background: '#ecebfd' }}>
                  추천
                </span>
              )}
            </div>
            <p className="ps-design-decision-time">{option.estimatedMinutesLabel}</p>
            <p className="ps-design-text">{option.description}</p>
          </button>
        ))}
      </div>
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
      <div className="ps-design-toc">
        {data.toc.map((item) => (
          <div className="ps-design-toc-row" key={item.id}>
            <span>{item.label}</span>
            <span
              className="ps-design-badge"
              style={{ background: item.status === 'done' ? '#e7f5ef' : '#fbe8c6' }}
            >
              {item.status === 'done' ? '✓' : '?'}
            </span>
          </div>
        ))}
      </div>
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
  onNavigate?: (step: StepKey) => void
}

export default function DesignPage({ data = MOCK_DESIGN_DOCUMENT, isExample = true, onNavigate }: DesignPageProps) {
  const [iamOption, setIamOption] = useState<IamOptionId>('template')

  return (
    <AppLayout
      activeStep="design"
      completedSteps={['start']}
      activeStepSubtitle="할 일 2"
      onSelectStep={onNavigate}
    >
      <div className="ps-design-layout">
        <div className="ps-design-main">
          <DesignDocument data={data} isExample={isExample} />
          <IamDecision options={data.iamOptions} selected={iamOption} onSelect={setIamOption} />
        </div>
        <DesignRail data={data} isExample={isExample} onNavigate={onNavigate} />
      </div>
    </AppLayout>
  )
}
