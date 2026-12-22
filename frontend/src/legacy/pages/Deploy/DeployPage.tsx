import { useState } from 'react'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import type {
  ApprovalRequestData,
  ApprovalSubmitStatus,
  AwsConnectionStatus,
  DeployOverviewData,
  DeploySubStep,
  GateVerdict,
} from '../../../types/deploy'
import { connectAwsRole, connectServerRole, DeployActionError, submitApproval } from './deployActions'
import type { ConnectCheck, DeployApprovalAction } from '../../../lib/serverGuardApi'
import { MOCK_APPROVAL_REQUEST, MOCK_DEPLOY_OVERVIEW, MOCK_IAM_ROLE_ARN } from './deploy.mock'
import { useBackendMode } from '../../../hooks/useBackendMode'
import { AWS_START_FEE_CARDS, AWS_START_SCOPE } from '../../../lib/awsStartScope'
import type { BackendModeState } from '../../../hooks/useBackendMode'
import NextStep from '../../components/NextStep/NextStep'
import Teardown from '../../components/Teardown/Teardown'
import MfaCodeInput from '../../components/MfaCodeInput/MfaCodeInput'
import { MFA_CODE_PATTERN } from '../../../lib/mfaCode'
import { useStepGuard } from '../../context/stepGuardContext'
import { deployFinished } from '../../../lib/stepGuard'
import type { DeployRecord } from '../../../lib/stepGuard'
import './DeployPage.css'

const GATE_VERDICT_LABEL: Record<GateVerdict, string> = {
  allow: '통과',
  hold: '보류',
  deny: '거부',
}

// 배포 화면 문구는 서버의 실제 모드에 맞춘다 — 실제 배포 모드에서 「시안이라 실행하지 않아요」라고 말하지 않게.
function overviewCopy(backend: BackendModeState): { title: string; pill: string; reason: string; footnote: string } {
  if (backend.mode !== null && !backend.deployEnabled) {
    return { title: '이 서버에서는 배포가 닫혀 있어요', pill: '실제 배포 승인 · 비활성', reason: '이 서버 설정으로는 승인할 수 없어요.', footnote: backend.deployBlockedReason ?? '' }
  }
  if (backend.mode === 'aws-start') {
    return {
      title: '실제 AWS에 만들 수 있어요 — 역할 연결과 승인 뒤에만',
      pill: '승인은 요청서에서',
      reason: backend.mfaOnScreen
        ? '역할 연결 → 요청서·범위(서버 1대 · 50분) 확인 → 인증 앱의 MFA 코드를 넣고 승인.'
        : '역할 연결 → 요청서·범위(서버 1대 · 50분) 확인 → 승인. 승인하면 서버를 띄운 터미널이 MFA 코드를 물어요.',
      footnote: '승인하면 실제 AWS에 자원을 만들어요(요금이 생겨요). CPC를 켜 두면 만든 뒤 50분에 지우기를 시도해요(CPC를 껐다면 다시 켜고 MFA 코드를 넣어야 이어져요). 만든 서버(EC2)는 50분에 스스로 꺼지고 종료되도록 예약해 두지만, 접속용 자원(보안 그룹·역할·프로파일)은 CPC가 지워야 해요.',
    }
  }
  if (backend.mode === 'engine') {
    return {
      title: '가상 환경에서 배포를 시험해요',
      pill: '승인은 요청서에서',
      reason: '역할 연결 → 요청서·예상 요금 확인 → 승인. 실제 AWS 자원은 만들지 않아요.',
      footnote: '실제 게이트·실행기가 가상 환경에서 돌아요. 실제 AWS 계정에는 아무것도 만들지 않아요.',
    }
  }
  return {
    title: '실제 배포는 아직 준비 중이에요',
    pill: '실제 배포 승인 · 비활성',
    reason: '접속 범위·권한·예상 요금을 확인한 뒤에만 승인할 수 있어요.',
    footnote: '화면 흐름을 확인하는 시안이에요. 모의 결과 보기는 실제 배포 승인이나 AWS 리소스 생성을 실행하지 않아요.',
  }
}

// 실행 결과(status) 표기 — 게이트 판정과 별개다. 모르는 값은 그대로 보여 준다.
const RUN_STATUS_LABEL: Record<string, string> = {
  created: '만들기 완료',
  approved: '승인됨(모의 — 실제로 만들지 않음)',
  deviation: '계획과 다르게 끝남',
  failed: '실패',
  held: '보류',
  denied: '거부',
}

type SubmitOutcome = { status: string; created: string[]; error: string | null }

// 승인 뒤 짧은 표기(자원 행 상태·사이드바 부제) — 계획대로 다 만들었을 때만 「만들기 완료」, 그 밖에는 아래 실행 결과를 보라고 한다.
function outcomeShortLabel(status: string): string {
  return status === 'created' ? '만들기 완료' : '실행 결과 확인'
}

// AWS 연결 단계 안내 — 누르는 탭이 아니라 진행 표시다. 지금 단계만 aria-current로 강조하고 나머지는 흐리게 둔다.
function AwsStepper({ labels, current }: { labels: string[]; current: number }) {
  return (
    <ol className="ps-deploy-aws-steps" aria-label="연결 단계 안내">
      {labels.map((label, index) => {
        const n = index + 1
        return (
          <li
            key={label}
            className={`ps-deploy-aws-step ps-deploy-aws-step--${n}${n === current ? ' ps-deploy-aws-step--current' : ''}`}
            aria-current={n === current ? 'step' : undefined}
          >
            <span className="ps-deploy-aws-step-num" aria-hidden="true">
              {n}
            </span>
            <span className="ps-deploy-aws-step-label">{label}</span>
          </li>
        )
      })}
    </ol>
  )
}

function DeployOverview({
  data,
  planId,
  awsStatus,
  onGoToAws,
  onViewApproval,
  onBackToDesign,
}: {
  data: DeployOverviewData
  planId: string
  awsStatus: AwsConnectionStatus
  onGoToAws: () => void
  onViewApproval: () => void
  onBackToDesign: () => void
}) {
  const awsStatValue =
    awsStatus === 'connected' ? '연결됨' : awsStatus === 'connecting' ? '연결 확인 중…' : '확인 전'
  const backend = useBackendMode() // 「연결됨」 옆 표기는 서버의 실제 실행 모드에서 온다(D-073 ①, web_backend.MODE_LABELS)
  const copy = overviewCopy(backend)
  const isAwsStart = backend.mode === 'aws-start' // 실제 배포 모드는 고정 예시 대신 실제 범위를 말한다(D-091 — 서버 1대·50분·외부 접속 없음, 금액은 계산하지 않음)

  return (
    <>
      <div className="ps-deploy-header">
        <div className="ps-deploy-header-row">
          <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
            03 · 배포
          </span>
          <p className="ps-deploy-header-note">
            {backend.mode === 'mock' ? '화면 구성 시안 · 실제 AWS 작업 없음' : backend.label}
          </p>
        </div>
        <h1 className="ps-deploy-title">{backend.mode === 'aws-start' ? AWS_START_SCOPE.title : '배포 전에 팀원 접속부터 확인해요'}</h1>
        <p className="ps-deploy-subtitle">{data.summaryLine}</p>
      </div>

      <div className="ps-deploy-readiness">
        <h2 className="ps-deploy-readiness-title">{copy.title}</h2>
        {backend.deployBlockedReason && <p className="ps-deploy-header-note">{backend.deployBlockedReason}</p>}
        <div className="ps-deploy-readiness-stats">
          <div className="ps-deploy-stat">
            <p className="ps-deploy-stat-label">{isAwsStart ? AWS_START_SCOPE.accessLabel : '팀원 접속 방식'}</p>
            <p className="ps-deploy-stat-value">{isAwsStart ? AWS_START_SCOPE.access : '확인 필요'}</p>
          </div>
          <button type="button" className="ps-deploy-stat ps-deploy-stat--action" onClick={onGoToAws}>
            <p className="ps-deploy-stat-label">AWS 계정·권한</p>
            <p className="ps-deploy-stat-value">{awsStatValue}</p>
            {awsStatus === 'connected' && <p className="ps-deploy-header-note">{backend.label}</p>}
            <span className="ps-deploy-stat-cta">{awsStatus === 'connected' ? '연결 다시 보기 ›' : '연결하기 ›'}</span>
          </button>
          <div className="ps-deploy-stat">
            <p className="ps-deploy-stat-label">{isAwsStart ? AWS_START_SCOPE.costLabel : '실제 예상 요금'}</p>
            <p className="ps-deploy-stat-value">{isAwsStart ? AWS_START_SCOPE.cost : '미산정'}</p>
            {isAwsStart && <p className="ps-deploy-header-note">{AWS_START_SCOPE.budget}</p>}
          </div>
        </div>
        <div className="ps-deploy-approval-gate-row">
          {/* 버튼이 아니라 안내 줄 — 승인은 요청서 화면에서 한다 */}
          <p className="ps-deploy-approval-info">
            <span aria-hidden="true">🔒</span> {copy.pill}
          </p>
          <p className="ps-deploy-approval-gate-reason">{copy.reason}</p>
        </div>
      </div>

      {/* 실제 배포 모드: 승인 화면을 떠났다 와도 이번 배포를 여기서 되돌릴 수 있게(정리 화면은 이 모드에서 쓰지 않는다).
          이 서버가 이 계획을 실행했을 때만 보인다 — Teardown이 스스로 숨는다 */}
      {backend.mode === 'aws-start' && <Teardown planId={planId} />}

      <div className="ps-deploy-columns">
        <div className="ps-deploy-resources">
          <h2 className="ps-deploy-section-title">이번에 검토할 자원</h2>
          {data.resources.map((resource) => (
            <div className="ps-deploy-resource-card" key={resource.name}>
              <p className="ps-deploy-resource-name">{resource.name}</p>
              <p className="ps-deploy-resource-type">{resource.type}</p>
              <p className="ps-deploy-resource-desc">{resource.description}</p>
            </div>
          ))}
        </div>
        <div className="ps-deploy-checklist">
          <h2 className="ps-deploy-section-title">배포 검토 체크리스트</h2>
          {data.checklist.map((item) => (
            <div className="ps-deploy-checklist-item" key={item.id}>
              <p className="ps-deploy-checklist-label">{isAwsStart && item.id === 'fee' ? AWS_START_SCOPE.checklistFeeLabel : item.label}</p>
              <p className="ps-deploy-checklist-desc">{isAwsStart && item.id === 'fee' ? AWS_START_SCOPE.checklistFee : item.description}</p>
            </div>
          ))}
          <div className="ps-deploy-checklist-condition">
            <p className="ps-deploy-checklist-condition-title">실제 배포 승인 조건</p>
            <p className="ps-deploy-checklist-condition-desc">
              {isAwsStart ? AWS_START_SCOPE.conditionText : '계정·권한 확인 + 팀 접속 범위 결정 + 예상 요금 확인 + 사용자의 명시적 승인'}
            </p>
          </div>
        </div>
      </div>

      <div className="ps-deploy-footer">
        <div className="ps-deploy-footer-row">
          <button type="button" className="ps-deploy-secondary-button" onClick={onBackToDesign}>
            설계로 돌아가기
          </button>
          <div className="ps-deploy-footer-spacer" />
          {(backend.mode === 'mock' || backend.mode === null) && (
            <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
              데모
            </span>
          )}
          <button type="button" className="ps-deploy-primary-button" onClick={onViewApproval}>
            {backend.mode === 'mock' || backend.mode === null ? '모의 배포 결과 보기' : '배포 승인 요청서 보기'}
          </button>
        </div>
        {copy.footnote && <p className="ps-deploy-footnote">{copy.footnote}</p>}
      </div>
    </>
  )
}

function AwsConnect({
  arn,
  onArnChange,
  status,
  error,
  onAutoFill,
  onConnect,
  onConnectServerRole,
  onBack,
  onContinue,
  checks,
}: {
  arn: string
  onArnChange: (value: string) => void
  status: AwsConnectionStatus
  error: string | null
  onAutoFill: () => void
  onConnect: () => void
  onConnectServerRole: () => void
  onBack: () => void
  onContinue: () => void
  checks: ConnectCheck[]
}) {
  const isConnecting = status === 'connecting'
  const isConnected = status === 'connected'
  const backend = useBackendMode()
  // 실제 배포 모드는 서버가 정한 시작용 역할 하나로만 배포한다 — 예시 ARN 채우기·역할 만들기 안내 대신 그 역할로 바로 연결한다.
  const serverRole = backend.mode === 'aws-start' ? backend.startRoleName : null

  return (
    <>
      <div className="ps-deploy-header">
        <div className="ps-deploy-header-row">
          <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
            03 · 배포
          </span>
          <p className="ps-deploy-header-note">
            AWS 연결 · {backend.mode === 'mock' ? '화면 구성 시안 · 실제 AWS 작업 없음' : backend.label}
          </p>
        </div>
        <h1 className="ps-deploy-title">CPC가 내 AWS에서 일할 수 있게 연결해요</h1>
        <p className="ps-deploy-subtitle">
          {serverRole
            ? '접근키를 붙여 넣지 않아요. 이 서버는 켤 때 정한 시작용 역할 하나로만 배포해요.'
            : '접근키를 만들어 붙여넣지 않아도 돼요. CPC 전용 역할을 한 번 만들면 연결이 끝나요.'}
        </p>
      </div>

      {/* 단계 표시(누르는 버튼이 아니라 안내) — 실제 배포 모드는 이 서버의 흐름대로 적는다.
          지금 단계: 실제 배포 모드는 이 화면의 일인 연결 확인(2), 통과하면 요청서 승인(3). 시안은 ARN을 넣었으면 연결 확인(3), 아니면 처음(1). */}
      {serverRole ? (
        <AwsStepper
          labels={['역할·정책 준비(처음 한 번, AWS 콘솔에서 템플릿)', '연결 확인(AWS 읽기만)', '요청서에서 MFA 넣고 승인']}
          current={isConnected ? 3 : 2}
        />
      ) : (
        <AwsStepper labels={['AWS 계정 로그인', 'CPC 역할 만들기', '연결 확인']} current={isConnected || arn.trim() ? 3 : 1} />
      )}

      <div className="ps-deploy-aws-grid">
        <div className="ps-deploy-aws-methods">
          {serverRole ? (
            <>
              <h2 className="ps-deploy-section-title">이 서버의 시작용 역할로 연결해요</h2>
              <div className="ps-deploy-aws-method ps-deploy-aws-method--recommended">
                <div className="ps-deploy-aws-method-head">
                  <span className="ps-deploy-badge" style={{ background: '#ddeffc' }}>
                    추천
                  </span>
                  <p className="ps-deploy-aws-method-title">역할 {serverRole}</p>
                </div>
                <p className="ps-deploy-aws-method-desc">
                  서버를 켤 때 정한 역할이에요(계정 번호는 화면에 보이지 않아요). 누르면 CPC가 AWS를 <strong>읽기만</strong> 해서 키·계정·역할·정책이
                  준비됐는지 확인해요 — MFA는 묻지 않고 아무것도 만들지 않아요. 역할이 아직 없다면 AWS 콘솔에 관리자로 한 번 로그인해
                  CloudFormation → 스택 생성 → 「템플릿 파일 업로드」에 저장소의{' '}
                  <code>docs/02_technical-design/policies/CFN템플릿-시작용-v01.json</code>을 올리고 스택 이름 <code>sg-start-permissions</code>로
                  만들어요(약 2분, 관리자 CLI 키는 필요 없어요). 관리자 CLI 프로파일이 이미 있다면 터미널의{' '}
                  <code>bash scripts/web_aws_setup.sh</code>도 같은 스택을 만들어요.
                </p>
                <button
                  type="button"
                  className="ps-deploy-primary-button"
                  disabled={isConnecting || isConnected || !backend.deployEnabled}
                  onClick={onConnectServerRole}
                >
                  {isConnected ? '연결됨 ✓' : isConnecting ? 'AWS에서 확인하는 중…' : checks.length ? '다시 확인' : '이 역할로 연결(확인)'}
                </button>
                {checks.length > 0 && (
                  <ul className="ps-deploy-aws-checks" aria-label="연결 확인 결과">
                    {checks.map((check) => (
                      <li key={check.key} className={`ps-deploy-aws-check ps-deploy-aws-check--${check.status}`}>
                        <span className="ps-deploy-aws-check-mark">{check.status === 'ok' ? '✅' : check.status === 'fail' ? '❌' : '⏳'}</span>
                        <div>
                          <p className="ps-deploy-aws-check-label">{check.label}</p>
                          {check.detail && <p className="ps-deploy-aws-check-detail">{check.detail}</p>}
                          {check.status === 'fail' && check.help && <p className="ps-deploy-aws-check-help">할 일: {check.help}</p>}
                          {check.status === 'fail' && check.link && (
                            <a className="ps-deploy-aws-check-link" href={check.link} target="_blank" rel="noreferrer noopener">
                              AWS 콘솔에서 열기 ↗
                            </a>
                          )}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
                {isConnected && <p className="ps-deploy-aws-next">다음: 아래 「연결 후 배포 검토로」를 눌러 요청서로 가요 →</p>}
              </div>
            </>
          ) : (
          <>
          <h2 className="ps-deploy-section-title">어떻게 역할을 만들까요?</h2>
          <div className="ps-deploy-aws-method ps-deploy-aws-method--recommended">
            <div className="ps-deploy-aws-method-head">
              <span className="ps-deploy-badge" style={{ background: '#ddeffc' }}>
                추천
              </span>
              <p className="ps-deploy-aws-method-title">자동으로 만들기</p>
            </div>
            <p className="ps-deploy-aws-method-desc">
              {backend.mode === 'engine'
                ? '가상 환경이라 실제 역할이 필요 없어요. 예시 ARN으로 연결 흐름을 확인해요.'
                : '시안 화면이에요. 콘솔에서 역할을 자동으로 만드는 기능은 아직 없어요 — 예시 ARN으로 흐름만 확인해요.'}
            </p>
            <button type="button" className="ps-deploy-primary-button" onClick={onAutoFill}>
              예시 ARN 채우기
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
            <button type="button" className="ps-deploy-secondary-button" disabled>
              단계별 안내(준비 중)
            </button>
          </div>
          </>
          )}
          <div className="ps-deploy-aws-arn">
            <p className="ps-deploy-aws-arn-label">{serverRole ? '또는 역할 ARN을 직접 붙여 넣기' : '만든 역할의 ARN을 붙여넣어 주세요'}</p>
            <div className="ps-deploy-aws-arn-row">
              <input
                className="ps-deploy-aws-arn-input"
                placeholder={MOCK_IAM_ROLE_ARN}
                value={arn}
                onChange={(event) => onArnChange(event.target.value)}
              />
              <button
                type="button"
                className="ps-deploy-primary-button"
                disabled={isConnecting || !backend.deployEnabled}
                onClick={onConnect}
              >
                {isConnecting ? '연결 확인 중…' : '연결 확인'}
              </button>
            </div>
            {error ? (
              <p className="ps-deploy-error-text">{error}</p>
            ) : (
              <p className="ps-deploy-aws-arn-hint">
                {serverRole ? '붙여 넣은 ARN도 서버 설정의 역할과 같아야 연결돼요.' : '예시 ARN 채우기를 누르면 이 칸이 채워져요.'}
              </p>
            )}
          </div>
        </div>

        <div className="ps-deploy-aws-permissions">
          <h2 className="ps-deploy-section-title">CPC가 받는 권한</h2>
          {serverRole ? (
            <>
              <div className="ps-deploy-aws-permission-box ps-deploy-aws-permission-box--allow">
                <p className="ps-deploy-aws-permission-title">할 수 있는 것</p>
                <p>✓ 승인한 서버(EC2) 1대와 SSM 접속용 보안 그룹·역할·프로파일 만들기(이 계획 태그만)</p>
                <p>✓ 이번 배포가 만든 자원 지우기(이 계획 태그만)</p>
                <p>✓ 배포한 서버 상태 읽기(운영 화면)</p>
              </div>
              <div className="ps-deploy-aws-permission-box ps-deploy-aws-permission-box--deny">
                <p className="ps-deploy-aws-permission-title">하지 않는 것</p>
                <p>× 이 계획 태그가 없는 자원 바꾸기·지우기</p>
                <p>× 권한 경계 밖의 권한 쓰기</p>
                <p>× MFA 코드 없이 만들기</p>
              </div>
              <p className="ps-deploy-aws-permission-note">
                {backend.mfaOnScreen
                  ? '승인할 때 요청서에서 인증 앱의 MFA 코드를 넣어요. 코드를 넣어야 실제로 만들어요.'
                  : '승인하면 서버를 띄운 터미널이 MFA 코드를 물어요. 코드를 넣어야 실제로 만들어요.'}
              </p>
            </>
          ) : (
            <>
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
            </>
          )}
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
        <div className="ps-deploy-footer-row ps-deploy-footer-row--top">
          <button type="button" className="ps-deploy-secondary-button" onClick={onBack}>
            배포로 돌아가기
          </button>
          <div className="ps-deploy-footer-spacer" />
          <div className="ps-deploy-action-with-reason">
            <button
              type="button"
              className="ps-deploy-primary-button"
              disabled={!isConnected}
              onClick={onContinue}
            >
              연결 후 배포 검토로
            </button>
            {!isConnected && !isConnecting && (
              <p className="ps-deploy-action-reason">
                {status === 'error' ? '연결 확인에서 막혔어요 — 위 안내대로 고친 뒤 다시 확인하면 열려요.' : '위에서 연결 확인을 통과하면 열려요.'}
              </p>
            )}
          </div>
        </div>
        <p className="ps-deploy-footnote">
          {backend.deployBlockedReason ??
            (serverRole
              ? '연결 확인은 AWS를 읽기만 해요(MFA 없이, 아무것도 만들지 않음) — 실제로 만드는 것은 요청서에서 승인하고 MFA 코드를 넣은 뒤예요.'
              : backend.mode === 'engine'
                ? '가상 환경 연결이에요. 실제 AWS 계정에 연결하지 않아요.'
                : '화면 흐름을 확인하는 시안이에요. 실제 AWS 계정 연결이나 역할 생성은 실행하지 않아요.')}
        </p>
      </div>
    </>
  )
}

function ApprovalRequest({
  data,
  approveBlockedReason,
  feeConfirmed,
  onToggleFeeConfirmed,
  mfaCode,
  onMfaCodeChange,
  submitStatus,
  submitError,
  submitVerdict,
  submitOutcome,
  isHoldResumeBusy,
  onSubmit,
  onHold,
  onResumeReview,
  onBackToDesign,
  onGoToOps,
  onGoToAws,
  awsConnected,
}: {
  data: ApprovalRequestData
  approveBlockedReason: string | null
  feeConfirmed: boolean
  onToggleFeeConfirmed: () => void
  mfaCode: string
  onMfaCodeChange: (next: string) => void
  submitStatus: ApprovalSubmitStatus
  submitError: string | null
  submitVerdict: GateVerdict | null
  submitOutcome: SubmitOutcome | null
  isHoldResumeBusy: boolean
  onSubmit: () => void
  onHold: () => void
  onResumeReview: () => void
  onBackToDesign: () => void
  onGoToOps: () => void
  onGoToAws: () => void
  awsConnected: boolean
}) {
  const isSubmitting = submitStatus === 'submitting'
  const isSubmitted = submitStatus === 'submitted'
  const isHeld = submitStatus === 'held'
  const canApprove = data.gate.verdict === 'allow' && !data.digestMismatch && !approveBlockedReason
  const backend = useBackendMode() // 승인 요청서·승인 판정 옆 표기도 서버의 실제 실행 모드에서 온다
  const guard = useStepGuard()
  // 운영으로 넘어가는 조건은 사이드바와 같은 함수(lib/stepGuard)에서 온다. 화면 단독일 때도 실행 결과로 한 번 더 막는다.
  const notFinished = submitOutcome !== null && !deployFinished(submitOutcome.status, backend.mode)
  const opsBlocked = guard('ops') ?? (notFinished ? '배포가 계획대로 끝나지 않아 운영 화면으로 넘어가지 않아요.' : null)
  // 승인이 끝나면 「승인 대기」·「만들 예정」 대신 실행 결과를 보인다(서버가 돌려준 실행 결과 status만 쓴다)
  const outcome = isSubmitted ? submitOutcome : null
  const isAwsStart = backend.mode === 'aws-start' // 실제 배포 모드: 금액을 계산하지 않으므로 「예상 요금 확인」이 아니라 범위(상한) 확인을 받는다
  const docBadge = outcome
    ? { label: RUN_STATUS_LABEL[outcome.status] ?? outcome.status, background: notFinished ? '#fdecea' : '#e7f5ef' }
    : { label: data.statusLabel, background: '#fbe8c6' }
  // 승인 버튼이 꺼져 있을 때 사용자가 채울 수 있는 것 중 남은 것만 적는다(게이트·계획 불일치·서버 설정은 위에 따로 적는다)
  const missing = [
    !awsConnected && 'AWS 연결',
    !feeConfirmed && (isAwsStart ? AWS_START_SCOPE.missing : '예상 요금 확인'),
    backend.mfaOnScreen && !MFA_CODE_PATTERN.test(mfaCode) && 'MFA 6자리',
  ].filter((item): item is string => Boolean(item))

  return (
    <div className="ps-deploy-approval-layout">
      <div className="ps-deploy-approval-main">
        <div className="ps-deploy-approval-doc">
          <div className="ps-deploy-approval-doc-head">
            <div className="ps-deploy-approval-doc-badges">
              <p className="ps-deploy-approval-doc-step">03 · 배포</p>
              <span className="ps-deploy-badge" style={{ background: docBadge.background }}>
                {docBadge.label}
              </span>
            </div>
            <h2 className="ps-deploy-approval-doc-title">{data.title}</h2>
            <p className="ps-deploy-approval-doc-line">{data.basisLabel}</p>
            <p className="ps-deploy-approval-doc-line ps-deploy-approval-doc-line--small">
              계획 ID {data.planId}
            </p>
            <p className="ps-deploy-approval-doc-code">확인 코드 {data.confirmationCode}</p>
            <p className="ps-deploy-header-note">
              {backend.label}
              {backend.mode === 'mock' ? '(승인 눌러도 실제로 만들지 않음)' : ''}
              {backend.mode !== null && !backend.deployEnabled ? '(이 서버에서는 배포가 닫혀 있어 승인할 수 없어요)' : ''}
            </p>
          </div>
          <div className="ps-deploy-approval-divider" />

          <section className="ps-deploy-approval-section">
            <h3 className="ps-deploy-approval-section-title">1. 만들 것 {data.resourceRows.length}개</h3>
            <div className="ps-deploy-approval-table">
              <div className="ps-deploy-approval-row ps-deploy-approval-row--head">
                <span>자원</span>
                <span>사양</span>
                <span>상태</span>
              </div>
              {data.resourceRows.map((row) => (
                <div className="ps-deploy-approval-row" key={row.name}>
                  <span className="ps-deploy-approval-cell-name">
                    <strong>{row.name}</strong>
                    <small>{row.sub}</small>
                  </span>
                  <span data-label="사양">{row.spec}</span>
                  <span data-label="상태" className="ps-deploy-approval-status">{outcome ? outcomeShortLabel(outcome.status) : row.statusLabel}</span>
                </div>
              ))}
            </div>
          </section>

          <section className="ps-deploy-approval-section">
            <h3 className="ps-deploy-approval-section-title">{isAwsStart ? AWS_START_SCOPE.feeTitle : '2. 예상 요금'}</h3>
            <div className="ps-deploy-approval-fee-cards">
              {(isAwsStart ? AWS_START_FEE_CARDS : data.fee.cards).map((card) => (
                <div className="ps-deploy-approval-fee-card" key={card.label}>
                  <p className="ps-deploy-approval-fee-label">{card.label}</p>
                  <p className="ps-deploy-approval-fee-value">{card.value}</p>
                </div>
              ))}
            </div>
            <p className="ps-deploy-approval-fee-note">{isAwsStart ? AWS_START_SCOPE.budget : data.fee.note}</p>
          </section>

          <section className="ps-deploy-approval-section">
            <h3 className="ps-deploy-approval-section-title">3. 조건</h3>
            <div className="ps-deploy-approval-conditions">
              {data.conditions.map((condition) => (
                <div className="ps-deploy-approval-condition-row" key={condition.label}>
                  <p className="ps-deploy-approval-condition-label">{condition.label}</p>
                  <p>{condition.value}</p>
                </div>
              ))}
            </div>
          </section>
        </div>

        <div className="ps-deploy-approval-user-card">
          {!isHeld ? (
            <>
              <p className="ps-deploy-approval-user-title">사용자 승인 필요</p>
              <p className="ps-deploy-approval-user-sub">{data.expiresAtLabel}</p>
              <p className="ps-deploy-approval-user-question">이 요청서대로 AWS에 만들까요?</p>
              {approveBlockedReason && <p className="ps-deploy-error-text">{approveBlockedReason}</p>}
              {data.digestMismatch && (
                <p className="ps-deploy-error-text">
                  설계 화면에서 검토한 계획과 이 화면이 지금 다시 분석한 계획이 달라요 — 보이는 자원·게이트
                  판정을 승인할 수 없어요. 설계 화면으로 돌아가 다시 확인해 주세요.
                </p>
              )}
              {!awsConnected && !isSubmitted && (
                <p className="ps-deploy-error-text">
                  먼저 AWS 역할을 연결해 주세요.{' '}
                  <button type="button" className="ps-deploy-approval-back-link" onClick={onGoToAws}>
                    AWS 연결로 가기 ›
                  </button>
                </p>
              )}
              {!data.digestMismatch && data.gate.verdict !== 'allow' && (
                <p className="ps-deploy-error-text">
                  게이트 판정이 "{GATE_VERDICT_LABEL[data.gate.verdict]}"이라 승인할 수 없어요 · {data.gate.message}
                </p>
              )}
              {/* 승인 결과가 있으면(다시 연 화면 포함) 승인 전 입력은 「승인 때」 상태로만 보인다 — 체크박스를 다시 비우거나 바꿀 수 없게(#238 리뷰) */}
              {isSubmitted ? (
                <p className="ps-deploy-approval-checkbox ps-deploy-approval-checkbox--done">
                  {isAwsStart ? AWS_START_SCOPE.confirmDone : '✓ 예상 요금 확인(승인 때 확인됨)'}
                </p>
              ) : (
                <label className="ps-deploy-approval-checkbox">
                  <input type="checkbox" checked={feeConfirmed} disabled={isSubmitting} onChange={onToggleFeeConfirmed} />
                  <span>{isAwsStart ? AWS_START_SCOPE.confirm : '예상 요금을 확인했어요'}</span>
                </label>
              )}
              {backend.mfaOnScreen && !isSubmitted && (
                <MfaCodeInput value={mfaCode} onChange={onMfaCodeChange} disabled={isSubmitting} />
              )}
              <div className="ps-deploy-approval-actions">
                <button
                  type="button"
                  className="ps-deploy-primary-button"
                  disabled={
                    !feeConfirmed ||
                    !canApprove ||
                    !awsConnected ||
                    isSubmitting ||
                    isSubmitted ||
                    backend.mode === null ||
                    !backend.deployEnabled ||
                    (backend.mfaOnScreen && !MFA_CODE_PATTERN.test(mfaCode))
                  }
                  onClick={onSubmit}
                >
                  {isSubmitting
                    ? backend.mode === 'aws-start'
                      ? backend.mfaOnScreen
                        ? 'AWS 세션을 만들고 배포하는 중…'
                        : 'MFA 코드를 기다려요(서버 터미널)…'
                      : '승인 처리 중…'
                    : isSubmitted
                      ? '승인 완료'
                      : '승인하고 만들기'}
                </button>
                <button
                  type="button"
                  className="ps-deploy-secondary-button"
                  disabled={isSubmitting || isSubmitted || isHoldResumeBusy}
                  onClick={onHold}
                >
                  보류
                </button>
                <button type="button" className="ps-deploy-secondary-button" onClick={onBackToDesign}>
                  설계서 고치기
                </button>
              </div>
              {!isSubmitting && !isSubmitted && missing.length > 0 && (
                <p className="ps-deploy-action-reason" role="status">
                  남은 것: {missing.join(' · ')}
                </p>
              )}
            </>
          ) : (
            <>
              <p className="ps-deploy-approval-user-sub">보류했어요. 승인 전까지 기다릴게요.</p>
              <div className="ps-deploy-approval-actions">
                <button
                  type="button"
                  className="ps-deploy-primary-button"
                  disabled={isHoldResumeBusy}
                  onClick={onResumeReview}
                >
                  승인 검토 재개
                </button>
                <button type="button" className="ps-deploy-secondary-button" onClick={onBackToDesign}>
                  설계서 고치기
                </button>
              </div>
            </>
          )}
          {submitError && <p className="ps-deploy-error-text">{submitError}</p>}
          {isSubmitted && submitVerdict && (
            <>
              <p className="ps-deploy-approval-user-sub">
                승인을 완료했어요 · 게이트 판정 {GATE_VERDICT_LABEL[submitVerdict]}
              </p>
              <p className="ps-deploy-header-note">{backend.label}</p>
              {submitOutcome && (
                <p className="ps-deploy-header-note">
                  실행 결과 · {RUN_STATUS_LABEL[submitOutcome.status] ?? submitOutcome.status}
                </p>
              )}
              {submitVerdict === 'allow' && notFinished && submitOutcome && (
                <p className="ps-deploy-error-text">
                  배포가 계획대로 끝나지 않았어요.{' '}
                  {submitOutcome.created.length > 0
                    ? `이미 만든 자원 ${submitOutcome.created.length}개(${submitOutcome.created.join(', ')})가 남아 있을 수 있어요.`
                    : '만든 자원은 없어요.'}
                  {submitOutcome.error ? ` 사유: ${submitOutcome.error}.` : ''} 운영 화면으로는 넘어가지 않아요 — 남은 자원을 확인하고
                  정리해 주세요.
                </p>
              )}
              {submitVerdict === 'allow' && <Teardown planId={data.planId} />}
              {submitVerdict === 'allow' && (
                <NextStep label="운영 화면에서 확인하기" onClick={onGoToOps} disabledReason={opsBlocked} />
              )}
            </>
          )}
        </div>
      </div>

      <aside className="ps-deploy-approval-rail">
        <div className="ps-deploy-approval-checks">
          <h3 className="ps-deploy-approval-checks-title">배포 전 확인</h3>
          {data.preChecks.map((check) => (
            <div className="ps-deploy-approval-check-item" key={check.label}>
              <p className="ps-deploy-approval-check-label">{check.label}</p>
              <p className="ps-deploy-approval-check-value">
                {/* 승인 결과가 있으면(다시 연 화면 포함) 승인 당시의 확인으로 보인다 — 승인은 연결·요금 확인 없이는 되지 않는다(화면이 막고 서버도 연결을 요구, #238 리뷰).
                    지금의 연결 상태로 꾸미지 않고 「승인 때」라고 구분한다 */}
                {check.label === 'IAM 역할 연결'
                  ? isSubmitted
                    ? '승인 때 연결 확인됨 ✓'
                    : awsConnected
                      ? '연결됨 ✓'
                      : '연결 전 — AWS 연결에서'
                  : check.value}
              </p>
            </div>
          ))}
          <div className="ps-deploy-approval-check-item">
            <p className="ps-deploy-approval-check-label">{isAwsStart ? AWS_START_SCOPE.checkLabel : '예상 요금 확인'}</p>
            <p className="ps-deploy-approval-check-value">{isSubmitted ? '승인 때 확인됨 ✓' : feeConfirmed ? '✓' : '?'}</p>
          </div>
          <div className="ps-deploy-approval-check-item">
            <p className="ps-deploy-approval-check-label">사용자 승인</p>
            <p className="ps-deploy-approval-check-value">{isSubmitted ? '✓' : '?'}</p>
          </div>
        </div>
        <div className="ps-deploy-approval-gate">
          <div className="ps-deploy-approval-gate-head">
            <p className="ps-deploy-approval-gate-title">게이트 판정</p>
            <span className="ps-deploy-badge" style={{ background: '#f3e4fd' }}>
              {GATE_VERDICT_LABEL[data.gate.verdict]}
            </span>
          </div>
          <p className="ps-deploy-approval-gate-text">{data.gate.message}</p>
        </div>
        <button type="button" className="ps-deploy-approval-back-link" onClick={onBackToDesign}>
          ‹ 설계로 돌아가기
        </button>
      </aside>
    </div>
  )
}

export default function DeployPage({
  overviewData = MOCK_DEPLOY_OVERVIEW,
  approvalData = MOCK_APPROVAL_REQUEST,
  onNavigate,
  onDeployResult,
  previousResult,
  approveBlockedReason = null,
}: {
  approveBlockedReason?: string | null
  overviewData?: DeployOverviewData
  approvalData?: ApprovalRequestData
  onNavigate?: (step: StepKey) => void
  onDeployResult?: (result: DeployRecord) => void
  previousResult?: DeployRecord // 앱이 기억하는 이 계획의 승인 결과 — 다른 단계에 다녀와 화면을 새로 그려도 결과를 그대로 보인다
}) {
  // 같은 계획의 결과만 복원한다(다른 계획의 결과로 이 계획을 「승인 완료」로 보이지 않게)
  const restored = previousResult && previousResult.planId === approvalData.planId ? previousResult : undefined
  const [subStep, setSubStep] = useState<DeploySubStep>('overview')

  const [arn, setArn] = useState('')
  const [awsStatus, setAwsStatus] = useState<AwsConnectionStatus>('idle')
  const [awsError, setAwsError] = useState<string | null>(null)
  const [awsChecks, setAwsChecks] = useState<ConnectCheck[]>([])

  const [feeConfirmed, setFeeConfirmed] = useState(false)
  const [mfaCode, setMfaCode] = useState('') // 실제 배포 모드: 이번 승인에만 쓰고 보낸 뒤 비운다
  const { mfaOnScreen } = useBackendMode()
  // 서버가 화면 입력을 받지 않게 바뀌면(다른 모드로 다시 켬) 남은 코드를 버린다 — 렌더 중에 이전 값과 비교해 조정한다(React 권장 방식, effect 아님)
  const [seenMfaOnScreen, setSeenMfaOnScreen] = useState(mfaOnScreen)
  if (seenMfaOnScreen !== mfaOnScreen) {
    setSeenMfaOnScreen(mfaOnScreen)
    if (!mfaOnScreen) setMfaCode('')
  }
  const [submitStatus, setSubmitStatus] = useState<ApprovalSubmitStatus>(restored ? 'submitted' : 'idle')
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitVerdict, setSubmitVerdict] = useState<GateVerdict | null>(restored?.verdict ?? null)
  const [submitOutcome, setSubmitOutcome] = useState<SubmitOutcome | null>(
    restored ? { status: restored.status, created: restored.created ?? [], error: restored.error ?? null } : null,
  )
  const [isHoldResumeBusy, setIsHoldResumeBusy] = useState(false)

  async function handleConnectAws() {
    setAwsStatus('connecting')
    setAwsError(null)
    try {
      const result = await connectAwsRole(approvalData.planId, arn)
      setAwsChecks(result.checks)
      setAwsStatus(result.connected ? 'connected' : 'error')
      if (!result.connected) setAwsError('연결 확인에서 막힌 항목이 있어요 — 위 안내대로 고친 뒤 다시 확인해 주세요.')
    } catch (error) {
      setAwsStatus('error')
      setAwsError(error instanceof DeployActionError ? error.message : '연결에 실패했어요.')
    }
  }

  async function handleConnectServerRole() {
    setAwsStatus('connecting')
    setAwsError(null)
    try {
      const result = await connectServerRole(approvalData.planId)
      setAwsChecks(result.checks)
      setAwsStatus(result.connected ? 'connected' : 'error')
      if (!result.connected) setAwsError('연결 확인에서 막힌 항목이 있어요 — 위 안내대로 고친 뒤 다시 확인해 주세요.')
    } catch (error) {
      setAwsStatus('error')
      setAwsError(error instanceof DeployActionError ? error.message : '연결에 실패했어요.')
    }
  }

  async function handleApprovalAction(action: DeployApprovalAction) {
    if (action === 'approve') {
      setSubmitStatus('submitting')
    } else {
      setIsHoldResumeBusy(true)
    }
    setSubmitError(null)
    try {
      const code = action === 'approve' && mfaOnScreen ? mfaCode : undefined
      setMfaCode('') // 승인이든 보류·재개든 누르면 버린다 — 코드는 이번 승인에만 쓰고, 보류 뒤 재개하면 새 코드를 넣는다(#230 리뷰)
      const result = await submitApproval(approvalData.planId, action, {
        digest: approvalData.digest,
        feeConfirmed,
        mfaCode: code,
      })
      if (action === 'approve') {
        setSubmitVerdict(result.verdict)
        setSubmitOutcome({ status: result.status, created: result.created, error: result.error })
        setSubmitStatus('submitted')
        onDeployResult?.({ planId: approvalData.planId, status: result.status, verdict: result.verdict, created: result.created, error: result.error })
      } else if (action === 'hold') {
        setSubmitStatus('held')
      } else {
        setSubmitStatus('idle')
      }
    } catch (error) {
      setSubmitStatus('error')
      setSubmitError(error instanceof DeployActionError ? error.message : '승인에 실패했어요.')
    } finally {
      if (action !== 'approve') setIsHoldResumeBusy(false)
    }
  }

  const goToDesign = () => onNavigate?.('design')

  return (
    <AppLayout
      activeStep="deploy"
      completedSteps={['start', 'design']}
      activeStepSubtitle={
        subStep !== 'approval'
          ? undefined
          : submitStatus === 'submitted' && submitOutcome
            ? outcomeShortLabel(submitOutcome.status)
            : '승인 대기'
      }
      onSelectStep={onNavigate}
    >
      {subStep === 'overview' && (
        <DeployOverview
          data={overviewData}
          planId={approvalData.planId}
          awsStatus={awsStatus}
          onGoToAws={() => setSubStep('aws')}
          onViewApproval={() => setSubStep('approval')}
          onBackToDesign={goToDesign}
        />
      )}
      {subStep === 'aws' && (
        <AwsConnect
          arn={arn}
          onArnChange={setArn}
          status={awsStatus}
          error={awsError}
          onAutoFill={() => setArn(MOCK_IAM_ROLE_ARN)}
          onConnect={handleConnectAws}
          onConnectServerRole={handleConnectServerRole}
          checks={awsChecks}
          onBack={() => setSubStep('overview')}
          onContinue={() => setSubStep('overview')}
        />
      )}
      {subStep === 'approval' && (
        <ApprovalRequest
          data={approvalData}
          approveBlockedReason={approveBlockedReason}
          feeConfirmed={feeConfirmed}
          mfaCode={mfaCode}
          onMfaCodeChange={setMfaCode}
          onToggleFeeConfirmed={() => setFeeConfirmed((value) => !value)}
          submitStatus={submitStatus}
          submitError={submitError}
          submitVerdict={submitVerdict}
          submitOutcome={submitOutcome}
          isHoldResumeBusy={isHoldResumeBusy}
          onSubmit={() => handleApprovalAction('approve')}
          onHold={() => handleApprovalAction('hold')}
          onResumeReview={() => handleApprovalAction('resume')}
          onBackToDesign={goToDesign}
          onGoToOps={() => onNavigate?.('ops')}
          onGoToAws={() => setSubStep('aws')}
          awsConnected={awsStatus === 'connected'}
        />
      )}
    </AppLayout>
  )
}
