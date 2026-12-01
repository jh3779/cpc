import { useState } from 'react'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import editableCheckIcon from '../../assets/editable-check-icon.svg'
import lockedIcon from '../../assets/locked-icon.svg'
import './DesignPage.css'

type IamOption = 'template' | 'manual'

type TocStatus = 'done' | 'pending'

const TOC_ITEMS: { label: string; status: TocStatus }[] = [
  { label: '1. 요약', status: 'done' },
  { label: '2. 분석 근거', status: 'done' },
  { label: '3. 구성', status: 'done' },
  { label: '4. 보안 · 접속', status: 'done' },
  { label: '5. 운영 정보', status: 'pending' },
  { label: '다음 · IAM 역할', status: 'pending' },
]

const SUMMARY_CARDS = [
  { label: '앱', value: 'Flask :5000' },
  { label: '서버', value: 'EC2 t3.micro' },
  { label: 'DB', value: 'PostgreSQL' },
  { label: '기간', value: '7일' },
  { label: '예산', value: '$10' },
]

const ANALYSIS_ROWS = [
  { item: '종류', judgment: '웹 앱', basis: 'app.py' },
  { item: '프레임워크', judgment: 'Flask 3.0', basis: 'requirements.txt · flask==3.0.0' },
  { item: '포트', judgment: '5000', basis: 'app.py · app.run(port=5000)' },
  { item: 'DB', judgment: 'PostgreSQL', basis: 'requirements.txt · psycopg2-binary==2.9.9' },
]

const RESOURCE_ROWS = [
  {
    name: 'EC2',
    spec: 't3.micro · 데이터 8GB · 공인 IP 있음 · IMDSv2',
    reason: 'Flask 앱(:5000)을 실행해요',
    fixed: false,
  },
  {
    name: 'RDS',
    spec: 'PostgreSQL · db.t3.micro · 20GB · 암호화 · 비공개',
    reason: 'psycopg2-binary로 PostgreSQL에 연결해요',
    fixed: false,
  },
  {
    name: 'Security Group',
    spec: 'inbound 없음 · outbound 443',
    reason: '외부 접속을 막아요',
    fixed: true,
  },
  {
    name: 'SSM',
    spec: 'Session Manager · IAM 인스턴스 프로필',
    reason: '포트를 열지 않고 접속해요',
    fixed: true,
  },
  {
    name: 'CloudWatch Logs',
    spec: '보존 14일',
    reason: '앱 오류를 모아 봐요',
    fixed: false,
  },
]

const SECURITY_NOTES = [
  '외부에서 들어오는 연결은 열지 않아요 (Security Group inbound 없음).',
  '팀원은 SSM Session Manager로만 서버에 접속해요.',
  'RDS는 외부에 공개하지 않고 저장 공간을 암호화해요.',
  '전체 권한(AdministratorAccess)은 쓰지 않아요.',
]

function DesignDocument() {
  return (
    <div className="ps-design-doc">
      <div className="ps-design-doc-meta">
        <div className="ps-design-doc-badges">
          <span className="ps-design-badge" style={{ background: '#ecebfd' }}>
            02 · 설계서
          </span>
          <span className="ps-design-badge" style={{ background: '#fbe8c6' }}>
            검토 중
          </span>
        </div>
        <h2 className="ps-design-doc-title">flask-postgres-basic 테스트 환경 설계서</h2>
        <p className="ps-design-doc-sub">
          작성 CPC 자동 작성 · 규칙 기반 / 작성일 2026-11-30 / 판 초안 v1 / 책임자 미정
        </p>
      </div>
      <div className="ps-design-divider" />

      <section className="ps-design-section">
        <h3 className="ps-design-section-title">1. 요약</h3>
        <p className="ps-design-text">
          Flask 웹 앱(flask-postgres-basic)을 7일 동안 팀이 테스트할 수 있도록 EC2 1대와 RDS
          PostgreSQL 1개를 만들어요. 외부에서 들어오는 연결은 열지 않고 팀원은 SSM으로만
          접속해요. 사용 기한(2026-12-07)이 지나면 정리 여부를 다시 물어요.
        </p>
        <div className="ps-design-summary-cards">
          {SUMMARY_CARDS.map((card) => (
            <div className="ps-design-summary-card" key={card.label}>
              <p className="ps-design-summary-label">{card.label}</p>
              <p className="ps-design-summary-value">{card.value}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="ps-design-section">
        <h3 className="ps-design-section-title">2. 분석 근거</h3>
        <p className="ps-design-text">
          프로젝트 파일을 정해진 규칙으로 읽은 결과예요. .env 같은 비밀 파일은 열지 않았어요.
        </p>
        <div className="ps-design-table ps-design-table--analysis">
          <div className="ps-design-table-row ps-design-table-row--head">
            <span>항목</span>
            <span>판단</span>
            <span>근거</span>
          </div>
          {ANALYSIS_ROWS.map((row) => (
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
          {RESOURCE_ROWS.map((row) => (
            <div className="ps-design-table-row" key={row.name}>
              <span className="ps-design-table-strong">{row.name}</span>
              <span>{row.spec}</span>
              <span>{row.reason}</span>
              <span>
                <img
                  src={row.fixed ? lockedIcon : editableCheckIcon}
                  alt={row.fixed ? '고정' : '변경 가능'}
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
          {SECURITY_NOTES.map((note) => (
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
            <span className="ps-design-badge" style={{ background: '#fbe8c6' }}>
              미정
            </span>
          </div>
          <div className="ps-design-kv-row">
            <span className="ps-design-kv-label">용도</span>
            <span>외부 프로젝트 적용 시험</span>
          </div>
          <div className="ps-design-kv-row">
            <span className="ps-design-kv-label">사용 기간</span>
            <span>7일 · 2026-12-07까지 · 지나면 정리 여부를 다시 물어요</span>
          </div>
          <div className="ps-design-kv-row">
            <span className="ps-design-kv-label">예상 비용</span>
            <span>배포 단계에서 확인 · 희망 예산 $10</span>
          </div>
        </div>
      </section>
    </div>
  )
}

function IamDecision({
  selected,
  onSelect,
}: {
  selected: IamOption
  onSelect: (option: IamOption) => void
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
        <button
          type="button"
          className={`ps-design-decision-option${selected === 'template' ? ' ps-design-decision-option--selected' : ''}`}
          onClick={() => onSelect('template')}
        >
          <div className="ps-design-decision-option-title">
            <span>템플릿으로 설정</span>
            <span className="ps-design-badge" style={{ background: '#ecebfd' }}>
              추천
            </span>
          </div>
          <p className="ps-design-decision-time">약 2분</p>
          <p className="ps-design-text">
            링크로 AWS 콘솔에 넘어가 CloudFormation으로 한 번에 만들어요.
          </p>
        </button>
        <button
          type="button"
          className={`ps-design-decision-option${selected === 'manual' ? ' ps-design-decision-option--selected' : ''}`}
          onClick={() => onSelect('manual')}
        >
          <div className="ps-design-decision-option-title">
            <span>직접 설정</span>
          </div>
          <p className="ps-design-decision-time">약 10분</p>
          <p className="ps-design-text">IAM 콘솔에서 단계별로 만들어요.</p>
        </button>
      </div>
    </div>
  )
}

function DesignRail() {
  return (
    <aside className="ps-design-rail">
      <div className="ps-design-toc">
        {TOC_ITEMS.map((item) => (
          <div className="ps-design-toc-row" key={item.label}>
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
        <p className="ps-design-gate-text">허용 범위 안이에요 · 통과</p>
      </div>
      <div className="ps-design-todo">
        <p className="ps-design-todo-title">할 일 2개 남음</p>
        <p className="ps-design-text">5. 운영 정보에서 책임자를 적어 주세요.</p>
        <button type="button" className="ps-design-confirm-button" disabled>
          이 설계서로 확정
        </button>
      </div>
    </aside>
  )
}

export default function DesignPage() {
  const [iamOption, setIamOption] = useState<IamOption>('template')

  return (
    <AppLayout activeStep="design" completedSteps={['start']} activeStepSubtitle="할 일 2">
      <div className="ps-design-layout">
        <div className="ps-design-main">
          <DesignDocument />
          <IamDecision selected={iamOption} onSelect={setIamOption} />
        </div>
        <DesignRail />
      </div>
    </AppLayout>
  )
}
