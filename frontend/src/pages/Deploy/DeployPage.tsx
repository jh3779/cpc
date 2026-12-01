import { useState } from 'react'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import './DeployPage.css'

type SubStep = 'overview' | 'aws' | 'approval'

const RESOURCE_PLAN_ROWS = [
  {
    name: 'Security Group',
    sub: 'server-guard-flask-postgres-basic-ssm-sg-95afc521186f',
    spec: 'inbound 없음 · outbound 443',
  },
  {
    name: 'IAM 역할 (서버용)',
    sub: 'sg-flask-postgres-basic-ssm-role-95afc521186f',
    spec: 'SSM 접속용 · AmazonSSMManagedInstanceCore',
  },
  {
    name: '인스턴스 프로필',
    sub: 'sg-flask-postgres-basic-ssm-profile-95afc521186f',
    spec: '위 역할을 서버에 연결',
  },
  { name: 'EC2', sub: '생성 후 정해져요', spec: 't3.micro · 데이터 8GB · 공인 IP · IMDSv2' },
  {
    name: 'RDS PostgreSQL',
    sub: 'sg-flask-postgres-basic-db-95afc521186f',
    spec: 'db.t3.micro · 20GB · 암호화 · 비공개',
  },
  {
    name: 'CloudWatch 로그 그룹',
    sub: '/sg/flask-postgres-basic-95afc521186f/app',
    spec: '보존 14일',
  },
]

const APPROVAL_CONDITIONS = [
  { label: '접속', value: '외부에서 들어오는 연결 없음 · SSM으로만' },
  { label: '책임자 · 용도', value: 'owner · 외부 프로젝트 적용 시험' },
  { label: '사용 기한', value: '2026-12-07 · 지나면 정리 여부를 다시 물어요' },
  { label: '실행 권한', value: '연결된 IAM 역할 · 이 역할이 허용하는 일만 해요' },
]

const DEMO_ARN = 'arn:aws:iam::123456789012:role/CPC-Agent'

function DeployOverview({
  isAwsConnected,
  onGoToAws,
  onViewApproval,
}: {
  isAwsConnected: boolean
  onGoToAws: () => void
  onViewApproval: () => void
}) {
  return (
    <>
      <div className="ps-deploy-header">
        <div className="ps-deploy-header-row">
          <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
            03 · 배포
          </span>
          <p className="ps-deploy-header-note">화면 구성 시안 · 실제 AWS 작업 없음</p>
        </div>
        <h1 className="ps-deploy-title">배포 전에 팀원 접속부터 확인해요</h1>
        <p className="ps-deploy-subtitle">
          팀 테스트 Flask · 총 7일 · DB 제외 · 희망 예산 $10은 목표 금액이에요.
        </p>
      </div>

      <div className="ps-deploy-readiness">
        <h2 className="ps-deploy-readiness-title">실제 배포는 아직 준비 중이에요</h2>
        <div className="ps-deploy-readiness-stats">
          <div className="ps-deploy-stat">
            <p className="ps-deploy-stat-label">팀원 접속 방식</p>
            <p className="ps-deploy-stat-value">확인 필요</p>
          </div>
          <button type="button" className="ps-deploy-stat ps-deploy-stat--action" onClick={onGoToAws}>
            <p className="ps-deploy-stat-label">AWS 계정·권한</p>
            <p className="ps-deploy-stat-value">{isAwsConnected ? '연결됨' : '확인 전'}</p>
          </button>
          <div className="ps-deploy-stat">
            <p className="ps-deploy-stat-label">실제 예상 요금</p>
            <p className="ps-deploy-stat-value">미산정</p>
          </div>
        </div>
        <div className="ps-deploy-approval-gate-row">
          <div className="ps-deploy-disabled-pill">실제 배포 승인 · 비활성</div>
          <p className="ps-deploy-approval-gate-reason">
            접속 범위·권한·예상 요금을 확인한 뒤에만 승인할 수 있어요.
          </p>
        </div>
      </div>

      <div className="ps-deploy-columns">
        <div className="ps-deploy-resources">
          <h2 className="ps-deploy-section-title">이번에 검토할 자원</h2>
          <div className="ps-deploy-resource-card">
            <p className="ps-deploy-resource-name">앱 실행 서버</p>
            <p className="ps-deploy-resource-type">EC2</p>
            <p className="ps-deploy-resource-desc">
              Flask 앱을 실행해요. 포트 5000의 팀 접속 범위를 먼저 정해야 해요.
            </p>
          </div>
          <div className="ps-deploy-resource-card">
            <p className="ps-deploy-resource-name">오류 확인 기록</p>
            <p className="ps-deploy-resource-type">CloudWatch Logs</p>
            <p className="ps-deploy-resource-desc">
              앱 실행 기록을 모을 로그 그룹 계획이에요. 실제 수집 상태는 확인 전이에요.
            </p>
          </div>
          <div className="ps-deploy-resource-card">
            <p className="ps-deploy-resource-name">PostgreSQL 제외</p>
            <p className="ps-deploy-resource-type">이번 초안에 DB 없음</p>
            <p className="ps-deploy-resource-desc">
              화면과 응답만 확인하는 테스트이므로, 데이터베이스 자원은 계획에서 제외했어요.
            </p>
          </div>
        </div>
        <div className="ps-deploy-checklist">
          <h2 className="ps-deploy-section-title">배포 검토 체크리스트</h2>
          <div className="ps-deploy-checklist-item">
            <p className="ps-deploy-checklist-label">01 계정·권한</p>
            <p className="ps-deploy-checklist-desc">
              어느 AWS 계정을 쓸지, 필요한 권한이 있는지 아직 확인하지 않았어요.
            </p>
          </div>
          <div className="ps-deploy-checklist-item">
            <p className="ps-deploy-checklist-label">02 접속 범위</p>
            <p className="ps-deploy-checklist-desc">
              팀원만 접속할지, 외부에서도 접근할지 정해야 해요.
            </p>
          </div>
          <div className="ps-deploy-checklist-item">
            <p className="ps-deploy-checklist-label">03 예상 요금</p>
            <p className="ps-deploy-checklist-desc">
              실제 예상 요금은 미산정이에요. 희망 예산 $10은 요금 견적이 아니에요.
            </p>
          </div>
          <div className="ps-deploy-checklist-condition">
            <p className="ps-deploy-checklist-condition-title">실제 배포 승인 조건</p>
            <p className="ps-deploy-checklist-condition-desc">
              계정·권한 확인 + 팀 접속 범위 결정 + 예상 요금 확인 + 사용자의 명시적 승인
            </p>
          </div>
        </div>
      </div>

      <div className="ps-deploy-footer">
        <div className="ps-deploy-footer-row">
          <button type="button" className="ps-deploy-secondary-button">
            설계로 돌아가기
          </button>
          <div className="ps-deploy-footer-spacer" />
          <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
            데모
          </span>
          <button type="button" className="ps-deploy-primary-button" onClick={onViewApproval}>
            모의 배포 결과 보기
          </button>
        </div>
        <p className="ps-deploy-footnote">
          화면 흐름을 확인하는 시안이에요. 모의 결과 보기는 실제 배포 승인이나 AWS 리소스 생성을
          실행하지 않아요.
        </p>
      </div>
    </>
  )
}

function AwsConnect({
  arn,
  onArnChange,
  isConnected,
  onAutoFill,
  onConfirmConnect,
  onBack,
  onContinue,
}: {
  arn: string
  onArnChange: (value: string) => void
  isConnected: boolean
  onAutoFill: () => void
  onConfirmConnect: () => void
  onBack: () => void
  onContinue: () => void
}) {
  return (
    <>
      <div className="ps-deploy-header">
        <div className="ps-deploy-header-row">
          <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
            03 · 배포
          </span>
          <p className="ps-deploy-header-note">AWS 연결 · 화면 구성 시안 · 실제 AWS 작업 없음</p>
        </div>
        <h1 className="ps-deploy-title">CPC가 내 AWS에서 일할 수 있게 연결해요</h1>
        <p className="ps-deploy-subtitle">
          접근키를 만들어 붙여넣지 않아도 돼요. CPC 전용 역할을 한 번 만들면 연결이 끝나요.
        </p>
      </div>

      <div className="ps-deploy-aws-steps">
        <div className="ps-deploy-aws-step ps-deploy-aws-step--1">1 AWS 계정 로그인</div>
        <span className="ps-deploy-aws-arrow">→</span>
        <div className="ps-deploy-aws-step ps-deploy-aws-step--2">2 CPC 역할 만들기</div>
        <span className="ps-deploy-aws-arrow">→</span>
        <div className="ps-deploy-aws-step ps-deploy-aws-step--3">3 연결 확인</div>
      </div>

      <div className="ps-deploy-aws-grid">
        <div className="ps-deploy-aws-methods">
          <h2 className="ps-deploy-section-title">어떻게 역할을 만들까요?</h2>
          <div className="ps-deploy-aws-method ps-deploy-aws-method--recommended">
            <div className="ps-deploy-aws-method-head">
              <span className="ps-deploy-badge" style={{ background: '#ddeffc' }}>
                추천
              </span>
              <p className="ps-deploy-aws-method-title">자동으로 만들기</p>
            </div>
            <p className="ps-deploy-aws-method-desc">
              버튼을 누르면 AWS 콘솔이 열리고, CPC에 필요한 권한만 담긴 역할이 미리 채워져
              있어요. "스택 생성"만 누르면 돼요.
            </p>
            <button type="button" className="ps-deploy-primary-button" onClick={onAutoFill}>
              AWS 콘솔에서 역할 만들기 ↗
            </button>
          </div>
          <div className="ps-deploy-aws-method">
            <div className="ps-deploy-aws-method-head">
              <span className="ps-deploy-badge" style={{ background: '#f7fafc' }}>
                익숙한 분
              </span>
              <p className="ps-deploy-aws-method-title">직접 만들기</p>
            </div>
            <p className="ps-deploy-aws-method-desc">
              IAM 콘솔에서 역할을 직접 만들고 싶다면 화면별 안내를 따라 하세요. 붙여넣을 정책
              JSON을 함께 드려요.
            </p>
            <button type="button" className="ps-deploy-secondary-button">
              단계별 안내 보기
            </button>
          </div>
          <div className="ps-deploy-aws-arn">
            <p className="ps-deploy-aws-arn-label">만든 역할의 ARN을 붙여넣어 주세요</p>
            <div className="ps-deploy-aws-arn-row">
              <input
                className="ps-deploy-aws-arn-input"
                placeholder={DEMO_ARN}
                value={arn}
                onChange={(event) => onArnChange(event.target.value)}
              />
              <button type="button" className="ps-deploy-primary-button" onClick={onConfirmConnect}>
                연결 확인
              </button>
            </div>
            <p className="ps-deploy-aws-arn-hint">자동으로 만들었다면 이 칸은 저절로 채워져요.</p>
          </div>
        </div>

        <div className="ps-deploy-aws-permissions">
          <h2 className="ps-deploy-section-title">CPC가 받는 권한</h2>
          <div className="ps-deploy-aws-permission-box ps-deploy-aws-permission-box--allow">
            <p className="ps-deploy-aws-permission-title">할 수 있는 것</p>
            <p>✓ 설계에서 승인한 서버(EC2) 만들기·중지</p>
            <p>✓ 오류 기록(CloudWatch Logs) 읽기</p>
            <p>✓ 예상 요금·사용량 조회</p>
          </div>
          <div className="ps-deploy-aws-permission-box ps-deploy-aws-permission-box--deny">
            <p className="ps-deploy-aws-permission-title">하지 않는 것</p>
            <p>× 결제 정보·카드 보기</p>
            <p>× 다른 사용자나 권한(IAM) 바꾸기</p>
            <p>× 내 승인 없이 자원 삭제하기</p>
          </div>
          <p className="ps-deploy-aws-permission-note">
            연결을 끊고 싶으면 AWS IAM에서 CPC-Agent 역할을 지우면 바로 끊겨요.
          </p>
        </div>
      </div>

      <div className="ps-deploy-glossary">
        <p className="ps-deploy-glossary-title">처음이라면 · 용어 풀이</p>
        <div className="ps-deploy-glossary-grid">
          <div className="ps-deploy-glossary-item">
            <p className="ps-deploy-glossary-term">IAM 역할</p>
            <p className="ps-deploy-glossary-desc">
              AWS에서 "누가 무엇을 할 수 있는지" 정한 출입증이에요. CPC는 이 출입증으로만 일해요.
            </p>
          </div>
          <div className="ps-deploy-glossary-item">
            <p className="ps-deploy-glossary-term">접근키(Access Key)</p>
            <p className="ps-deploy-glossary-desc">
              비밀번호처럼 유출되면 위험한 열쇠예요. CPC는 접근키를 받지 않아요.
            </p>
          </div>
          <div className="ps-deploy-glossary-item">
            <p className="ps-deploy-glossary-term">ARN</p>
            <p className="ps-deploy-glossary-desc">AWS 자원마다 붙는 고유 주소예요. 역할을 찾을 때 써요.</p>
          </div>
        </div>
      </div>

      <div className="ps-deploy-footer">
        <div className="ps-deploy-footer-row">
          <button type="button" className="ps-deploy-secondary-button" onClick={onBack}>
            배포로 돌아가기
          </button>
          <div className="ps-deploy-footer-spacer" />
          <button
            type="button"
            className="ps-deploy-primary-button"
            disabled={!isConnected}
            onClick={onContinue}
          >
            연결 후 배포 검토로
          </button>
        </div>
        <p className="ps-deploy-footnote">
          화면 흐름을 확인하는 시안이에요. 실제 AWS 계정 연결이나 역할 생성은 실행하지 않아요.
        </p>
      </div>
    </>
  )
}

function ApprovalRequest({
  feeConfirmed,
  onToggleFeeConfirmed,
}: {
  feeConfirmed: boolean
  onToggleFeeConfirmed: () => void
}) {
  return (
    <div className="ps-deploy-approval-layout">
      <div className="ps-deploy-approval-main">
        <div className="ps-deploy-approval-doc">
          <div className="ps-deploy-approval-doc-head">
            <div className="ps-deploy-approval-doc-badges">
              <p className="ps-deploy-approval-doc-step">03 · 배포</p>
              <span className="ps-deploy-badge" style={{ background: '#fbe8c6' }}>
                승인 대기
              </span>
            </div>
            <h2 className="ps-deploy-approval-doc-title">생성 승인 요청서</h2>
            <p className="ps-deploy-approval-doc-line">근거 확정된 설계서 v1</p>
            <p className="ps-deploy-approval-doc-line ps-deploy-approval-doc-line--small">
              계획 ID plan-flask-postgres-basic-202611300201-95afc521186f
            </p>
            <p className="ps-deploy-approval-doc-code">확인 코드 e360d37a</p>
          </div>
          <div className="ps-deploy-approval-divider" />

          <section className="ps-deploy-approval-section">
            <h3 className="ps-deploy-approval-section-title">1. 만들 것 6개</h3>
            <div className="ps-deploy-approval-table">
              <div className="ps-deploy-approval-row ps-deploy-approval-row--head">
                <span>자원</span>
                <span>사양</span>
                <span>상태</span>
              </div>
              {RESOURCE_PLAN_ROWS.map((row) => (
                <div className="ps-deploy-approval-row" key={row.name}>
                  <span className="ps-deploy-approval-cell-name">
                    <strong>{row.name}</strong>
                    <small>{row.sub}</small>
                  </span>
                  <span>{row.spec}</span>
                  <span className="ps-deploy-approval-status">만들 예정</span>
                </div>
              ))}
            </div>
          </section>

          <section className="ps-deploy-approval-section">
            <h3 className="ps-deploy-approval-section-title">2. 예상 요금</h3>
            <div className="ps-deploy-approval-fee-cards">
              <div className="ps-deploy-approval-fee-card">
                <p className="ps-deploy-approval-fee-label">켜 두는 동안 하루</p>
                <p className="ps-deploy-approval-fee-value">[하루 금액]</p>
              </div>
              <div className="ps-deploy-approval-fee-card">
                <p className="ps-deploy-approval-fee-label">7일 합계</p>
                <p className="ps-deploy-approval-fee-value">[7일 금액]</p>
              </div>
              <div className="ps-deploy-approval-fee-card">
                <p className="ps-deploy-approval-fee-label">희망 예산</p>
                <p className="ps-deploy-approval-fee-value">$10</p>
              </div>
            </div>
            <p className="ps-deploy-approval-fee-note">
              가장 큰 비중은 RDS예요. 쓰지 않을 때 EC2를 멈추면 줄일 수 있어요.
            </p>
          </section>

          <section className="ps-deploy-approval-section">
            <h3 className="ps-deploy-approval-section-title">3. 조건</h3>
            <div className="ps-deploy-approval-conditions">
              {APPROVAL_CONDITIONS.map((condition) => (
                <div className="ps-deploy-approval-condition-row" key={condition.label}>
                  <p className="ps-deploy-approval-condition-label">{condition.label}</p>
                  <p>{condition.value}</p>
                </div>
              ))}
            </div>
          </section>
        </div>

        <div className="ps-deploy-approval-user-card">
          <p className="ps-deploy-approval-user-title">사용자 승인 필요</p>
          <p className="ps-deploy-approval-user-sub">
            응답 만료 11-30 03:01 · 응답이 없으면 아무것도 만들지 않아요
          </p>
          <p className="ps-deploy-approval-user-question">이 요청서대로 AWS에 만들까요?</p>
          <label className="ps-deploy-approval-checkbox">
            <input type="checkbox" checked={feeConfirmed} onChange={onToggleFeeConfirmed} />
            <span>예상 요금을 확인했어요</span>
          </label>
          <div className="ps-deploy-approval-actions">
            <button type="button" className="ps-deploy-primary-button" disabled={!feeConfirmed}>
              승인하고 만들기
            </button>
            <button type="button" className="ps-deploy-secondary-button">
              보류
            </button>
            <button type="button" className="ps-deploy-secondary-button">
              설계서 고치기
            </button>
          </div>
        </div>
      </div>

      <aside className="ps-deploy-approval-rail">
        <div className="ps-deploy-approval-checks">
          <h3 className="ps-deploy-approval-checks-title">배포 전 확인</h3>
          <div className="ps-deploy-approval-check-item">
            <p className="ps-deploy-approval-check-label">설계서 확정</p>
            <p className="ps-deploy-approval-check-value">✓ v1</p>
          </div>
          <div className="ps-deploy-approval-check-item">
            <p className="ps-deploy-approval-check-label">IAM 역할 연결</p>
            <p className="ps-deploy-approval-check-value">✓ 설계에서</p>
          </div>
          <div className="ps-deploy-approval-check-item">
            <p className="ps-deploy-approval-check-label">예상 요금 확인</p>
            <p className="ps-deploy-approval-check-value">{feeConfirmed ? '✓' : '?'}</p>
          </div>
          <div className="ps-deploy-approval-check-item">
            <p className="ps-deploy-approval-check-label">사용자 승인</p>
            <p className="ps-deploy-approval-check-value">?</p>
          </div>
        </div>
        <div className="ps-deploy-approval-gate">
          <div className="ps-deploy-approval-gate-head">
            <p className="ps-deploy-approval-gate-title">게이트 판정</p>
            <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
              통과
            </span>
          </div>
          <p className="ps-deploy-approval-gate-text">
            확인 코드 e360d37a는 같은 계획인지 알아보는 코드예요. 설계서가 바뀌면 코드도
            달라지고 다시 승인해야 해요.
          </p>
        </div>
        <button type="button" className="ps-deploy-approval-back-link">
          ‹ 설계로 돌아가기
        </button>
      </aside>
    </div>
  )
}

export default function DeployPage({
  onNavigate,
}: {
  onNavigate?: (step: StepKey) => void
}) {
  const [subStep, setSubStep] = useState<SubStep>('overview')
  const [awsArn, setAwsArn] = useState('')
  const [isAwsConnected, setIsAwsConnected] = useState(false)
  const [feeConfirmed, setFeeConfirmed] = useState(false)

  return (
    <AppLayout
      activeStep="deploy"
      completedSteps={['start', 'design']}
      activeStepSubtitle={subStep === 'approval' ? '승인 대기' : undefined}
      onSelectStep={onNavigate}
    >
      {subStep === 'overview' && (
        <DeployOverview
          isAwsConnected={isAwsConnected}
          onGoToAws={() => setSubStep('aws')}
          onViewApproval={() => setSubStep('approval')}
        />
      )}
      {subStep === 'aws' && (
        <AwsConnect
          arn={awsArn}
          onArnChange={setAwsArn}
          isConnected={isAwsConnected}
          onAutoFill={() => setAwsArn(DEMO_ARN)}
          onConfirmConnect={() => {
            if (awsArn.trim()) setIsAwsConnected(true)
          }}
          onBack={() => setSubStep('overview')}
          onContinue={() => setSubStep('overview')}
        />
      )}
      {subStep === 'approval' && (
        <ApprovalRequest
          feeConfirmed={feeConfirmed}
          onToggleFeeConfirmed={() => setFeeConfirmed((value) => !value)}
        />
      )}
    </AppLayout>
  )
}
