import AppLayout from '../../layouts/AppLayout/AppLayout'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import { useCleanup } from '../../../hooks/useCleanup'
import type { ApprovalContext } from '../../../api/cleanup'
import type { CleanupApprovalResponse, CleanupPlanResponse } from '../../../api/cleanup'
import type {
  AsyncStatus,
  BackupState,
  CleanupReReviewData,
  CleanupResultData,
  CleanupStepTab,
  CleanupSubStep,
} from '../../../types/cleanup'
import { MOCK_PLAN_ID } from '../Deploy/deploy.mock'
import { BACKEND_MODE_NOTE, useBackendMode } from '../../../hooks/useBackendMode'
import { useStepGuard } from '../../context/stepGuardContext'
import { CLEANUP_OFF_IN_AWS_START } from '../../../lib/stepGuard'
import './CleanupPage.css'

function computeStepTabs(subStep: CleanupSubStep, backupState: BackupState): CleanupStepTab[] {
  const pastPlan = subStep !== 'plan'
  const backupCurrent = subStep === 'plan' && backupState === 'done'

  return [
    { key: 'target', title: '01 대상 확인', status: pastPlan || backupState === 'done' ? 'done' : 'current' },
    { key: 'backup', title: '02 백업', status: pastPlan ? 'done' : backupCurrent ? 'current' : 'upcoming' },
    {
      key: 'approval',
      title: '03 사람 승인',
      status:
        subStep === 'approval' || subStep === 'reReview' || subStep === 'reApproval'
          ? 'current'
          : subStep === 'result'
            ? 'done'
            : 'upcoming',
    },
    { key: 'result', title: '04 결과', status: subStep === 'result' ? 'current' : 'upcoming' },
  ]
}

function StepTabs({ tabs }: { tabs: CleanupStepTab[] }) {
  const statusLabel: Record<CleanupStepTab['status'], string> = {
    current: '현재 단계',
    done: '확인 완료',
    upcoming: '다음 단계',
  }

  return (
    <div className="ps-cleanup-tabs">
      {tabs.map((tab) => (
        <div key={tab.key} className={`ps-cleanup-tab${tab.status === 'current' ? ' ps-cleanup-tab--current' : ''}`}>
          <p className="ps-cleanup-tab-title">{tab.title}</p>
          <p className="ps-cleanup-tab-status">{statusLabel[tab.status]}</p>
        </div>
      ))}
    </div>
  )
}

function InfoRail() {
  const backend = useBackendMode() // 「시안인지·실제 엔진인지·실제 AWS인지」는 서버의 실제 실행 모드에서 온다
  const note = BACKEND_MODE_NOTE[backend.mode ?? 'unknown']
  return (
    <aside className="ps-cleanup-rail">
      <div className="ps-cleanup-rail-card">
        <h2 className="ps-cleanup-rail-title">관심 정보</h2>
        <div className="ps-cleanup-rail-item">
          <p className="ps-cleanup-rail-item-title">앱 접속 중단</p>
          <p className="ps-cleanup-rail-item-desc">EC2 삭제 후에는 앱에 접속할 수 없어요.</p>
        </div>
        <div className="ps-cleanup-rail-item">
          <p className="ps-cleanup-rail-item-title">DB 삭제</p>
          <p className="ps-cleanup-rail-item-desc">프로젝트 DB를 삭제해요. 원본 DB는 되돌릴 수 없어요.</p>
        </div>
        <div className="ps-cleanup-rail-item">
          <p className="ps-cleanup-rail-item-title">백업 보존</p>
          <p className="ps-cleanup-rail-item-desc">DB 사본은 7일간 남겨요. 보존 기간을 꼭 확인해요.</p>
        </div>
        <div className="ps-cleanup-rail-item">
          <p className="ps-cleanup-rail-item-title">남을 수 있는 비용</p>
          <p className="ps-cleanup-rail-item-desc">백업과 남은 자원에는 비용이 계속 생길 수 있어요.</p>
        </div>
      </div>
      <div className="ps-cleanup-rail-note">
        <p className="ps-cleanup-rail-note-title">{note.title}</p>
        <p className="ps-cleanup-rail-note-desc">{backend.label}</p>
        <p className="ps-cleanup-rail-note-desc">{note.desc}</p>
      </div>
    </aside>
  )
}

function LoadingOrError({ status, label }: { status: AsyncStatus; label: string }) {
  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-footnote">{status === 'error' ? `${label}을(를) 불러오지 못했어요.` : '불러오는 중…'}</p>
    </div>
  )
}

function PlanAndBackup({
  tabs,
  data,
  backupActionStatus,
  backupActionError,
  onBackupAction,
  onContinueToApproval,
}: {
  tabs: CleanupStepTab[]
  data: CleanupPlanResponse
  backupActionStatus: AsyncStatus
  backupActionError: string | null
  onBackupAction: () => void
  onContinueToApproval: () => void
}) {
  const { backupState } = data
  const isBusy = backupActionStatus === 'loading' || backupState === 'loading' // 서버가 백그라운드로 백업 중(실제 AWS 모드)이어도 다시 누르지 않게
  const backend = useBackendMode()
  const costSuffix = backend.mode === 'mock' ? ' · 예시' : '' // 금액이 예시인 것은 mock 모드뿐(다른 모드는 「계산하지 않음」)
  const backendUnknown = backend.mode === null // 서버 모드를 모르면 백업·승인(위험 작업) 버튼을 막는다

  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">05 · 정리</p>
      <h1 className="ps-cleanup-title">계획과 백업</h1>
      <p className="ps-cleanup-subtitle">{data.project}</p>
      <div className="ps-cleanup-banner">
        <p className="ps-cleanup-banner-title">
          {data.overdue
            ? '사용 기한이 지났어요. 환경은 아직 실행 중이고 비용이 발생할 수 있어요.'
            : '정리할 자원을 확인해 주세요.'}
        </p>
      </div>
      <StepTabs tabs={tabs} />
      <div className="ps-cleanup-divider" />

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">1. 삭제할 것과 남길 것</h2>
        <div className="ps-cleanup-table">
          <div className="ps-cleanup-row ps-cleanup-row--head">
            <span>자원</span>
            <span>정리 계획</span>
            <span>현재 상태</span>
          </div>
          {data.resources.map((row) => (
            <div className="ps-cleanup-row" key={row.name}>
              <span className="ps-cleanup-cell-strong">{row.name}</span>
              <span data-label="정리 계획">{row.plan}</span>
              <span data-label="현재 상태">{row.status}</span>
            </div>
          ))}
        </div>
        <p className="ps-cleanup-note">앱 로그는 남겨요. 보존 기간이 끝나면 자동으로 지워져요.</p>
      </section>

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">2. DB 사본 남기기</h2>
        <p className="ps-cleanup-body-text">나중에 테스트 데이터를 다시 쓰거나 복구할 수 있도록 DB 사본을 남겨요.</p>
        <div className="ps-cleanup-table">
          <div className="ps-cleanup-row ps-cleanup-row--head">
            <span>백업 대상</span>
            <span>보존 기간</span>
            <span>저장 비용{costSuffix}</span>
          </div>
          {data.backupTargets.map((row) => (
            <div className="ps-cleanup-row" key={row.target}>
              <span className="ps-cleanup-cell-strong">{row.target}</span>
              <span data-label="보존 기간">{row.retention}</span>
              <span data-label={`저장 비용${costSuffix}`}>{row.cost}</span>
            </div>
          ))}
        </div>
        {backupState === 'idle' && (
          <div className="ps-cleanup-info-box">
            <p className="ps-cleanup-info-box-title">백업 전 · 아직 사본이 없어요.</p>
            <p className="ps-cleanup-info-box-desc">먼저 백업을 만들고 완료 상태를 확인해 주세요.</p>
          </div>
        )}
        {backupState === 'loading' && (
          <div className="ps-cleanup-info-box">
            <p className="ps-cleanup-info-box-title">백업 진행 중 · 스냅샷과 복원 검사를 기다려요.</p>
            <p className="ps-cleanup-info-box-desc">끝나면 이 화면이 저절로 바뀌어요.</p>
          </div>
        )}
        {backupState === 'failed' && (
          <div className="ps-cleanup-info-box">
            <p className="ps-cleanup-info-box-title">백업 실패 · 아직 쓸 수 있는 사본이 없어요.</p>
            <p className="ps-cleanup-info-box-desc">
              {backend.mode === 'mock'
                ? '백업 권한을 확인하지 못했어요. 권한을 확인한 뒤 다시 시도해 주세요.'
                : '백업이나 복원 검사를 마치지 못했어요(권한·만드는 중인 스냅샷·남은 임시 볼륨 등). 서버 감사 기록에서 사유를 확인한 뒤 다시 시도해 주세요.'}
            </p>
          </div>
        )}
        {backupState === 'done' && (
          <div className="ps-cleanup-info-box">
            <p className="ps-cleanup-info-box-title">백업 완료 · 사본을 확인했어요.</p>
            <p className="ps-cleanup-info-box-desc">
              백업 이름 {data.backupName} · 보존 기간 {data.backupRetentionLabel}
            </p>
          </div>
        )}
      </section>

      <div className="ps-cleanup-actions">
        {backupState !== 'done' && (
          <>
            <button type="button" className="ps-cleanup-button-amber" disabled={isBusy || backendUnknown} onClick={onBackupAction}>
              {backupState === 'loading' ? '백업 진행 중…' : isBusy ? '백업 요청 중…' : backupState === 'failed' ? '다시 시도' : '백업 만들기'}
            </button>
            <button type="button" className="ps-cleanup-button-disabled" disabled>
              삭제 전 최종 확인
            </button>
          </>
        )}
        {backupState === 'done' && (
          <button type="button" className="ps-cleanup-button-amber" onClick={onContinueToApproval}>
            삭제 전 최종 확인
          </button>
        )}
      </div>
      {backupActionStatus === 'error' && <p className="ps-cleanup-error-text">{backupActionError}</p>}
      <p className="ps-cleanup-footnote">
        {backupState === 'done'
          ? '다음 화면에서 사람이 승인해야 삭제를 시작해요.'
          : backupState === 'failed'
            ? '백업을 확인하지 못해 삭제 단계로 갈 수 없어요.'
            : '백업 완료 전에는 삭제 단계로 갈 수 없어요.'}
      </p>
    </div>
  )
}

function Approval({
  tabs,
  data,
  submitStatus,
  submitError,
  checked,
  onToggleChecked,
  onApprove,
  onHold,
  onResumeReview,
  onBack,
}: {
  tabs: CleanupStepTab[]
  data: CleanupApprovalResponse
  submitStatus: AsyncStatus
  submitError: string | null
  checked: boolean
  onToggleChecked: () => void
  onApprove: () => void
  onHold: () => void
  onResumeReview: () => void
  onBack: () => void
}) {
  const isSubmitting = submitStatus === 'loading'
  const backend = useBackendMode()
  const costSuffix = backend.mode === 'mock' ? ' · 예시' : '' // 금액이 예시인 것은 mock 모드뿐(다른 모드는 「계산하지 않음」)
  const backendUnknown = backend.mode === null // 서버 모드를 모르면 백업·승인(위험 작업) 버튼을 막는다

  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">05 · 정리</p>
      <h1 className="ps-cleanup-title">사람 승인</h1>
      <p className="ps-cleanup-subtitle">{data.project}</p>
      <StepTabs tabs={tabs} />
      <div className="ps-cleanup-divider" />
      <div className="ps-cleanup-banner">
        <p className="ps-cleanup-banner-title">
          {data.held ? '보류 중 · 삭제를 시작하지 않았어요.' : '승인 대기 · 사람이 승인하면 삭제를 시작해요.'}
        </p>
      </div>

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">1. 백업 확인 완료</h2>
        <div className="ps-cleanup-table">
          <div className="ps-cleanup-row ps-cleanup-row--head">
            <span>백업 이름</span>
            <span>보존 기간</span>
            <span>저장 비용{costSuffix}</span>
          </div>
          <div className="ps-cleanup-row">
            <span className="ps-cleanup-cell-strong">{data.backupRow.name}</span>
            <span data-label="보존 기간">{data.backupRow.retention}</span>
            <span data-label={`저장 비용${costSuffix}`}>{data.backupRow.cost}</span>
          </div>
        </div>
        <p className="ps-cleanup-note">DB 사본이 있어요. 원본 DB를 지워도 이 사본은 남겨요.</p>
      </section>

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">2. 삭제할 대상과 보존 대상</h2>
        <div className="ps-cleanup-table ps-cleanup-table--wide">
          <div className="ps-cleanup-row ps-cleanup-row--head ps-cleanup-row--2col">
            <span>구분</span>
            <span>대상</span>
          </div>
          {data.deleteSection.map((line) => (
            <div className="ps-cleanup-row ps-cleanup-row--2col" key={line.label}>
              <span className="ps-cleanup-cell-strong">{line.label}</span>
              <span data-label="대상" className="ps-cleanup-cell-multiline">
                {Array.isArray(line.value) ? line.value.map((v) => <span key={v}>{v}</span>) : line.value}
              </span>
            </div>
          ))}
        </div>
      </section>

      <div className="ps-cleanup-info-box">
        <p className="ps-cleanup-info-box-title">접속 중단과 남는 비용</p>
        {data.costNoteLines.map((line) => (
          <p className="ps-cleanup-info-box-desc" key={line}>
            {line}
          </p>
        ))}
      </div>

      {!data.held ? (
        <div className="ps-cleanup-approval-box">
          <label className="ps-cleanup-checkbox">
            <input type="checkbox" checked={checked} onChange={onToggleChecked} />
            <span>{data.checklistLabel}</span>
          </label>
          <p className="ps-cleanup-note">체크는 확인만 해요. 아래 최종 승인 버튼을 눌러야 시작해요.</p>
          <div className="ps-cleanup-actions">
            <button
              type="button"
              className="ps-cleanup-button-primary"
              disabled={!checked || isSubmitting || backendUnknown}
              onClick={onApprove}
            >
              {isSubmitting ? '처리 중…' : '승인하고 삭제 시작'}
            </button>
            <button type="button" className="ps-cleanup-button-outline" disabled={isSubmitting} onClick={onHold}>
              보류
            </button>
            <button type="button" className="ps-cleanup-button-outline" disabled={isSubmitting} onClick={onBack}>
              돌아가기
            </button>
          </div>
        </div>
      ) : (
        <div className="ps-cleanup-approval-box">
          <p className="ps-cleanup-note">보류했어요. 승인 전까지 기다릴게요.</p>
          <div className="ps-cleanup-actions">
            <button type="button" className="ps-cleanup-button-amber" disabled={isSubmitting} onClick={onResumeReview}>
              승인 검토 재개
            </button>
            <button type="button" className="ps-cleanup-button-outline" disabled={isSubmitting} onClick={onBack}>
              돌아가기
            </button>
          </div>
        </div>
      )}
      {submitStatus === 'error' && <p className="ps-cleanup-error-text">{submitError}</p>}
      <p className="ps-cleanup-footnote">
        요청 내용이 바뀌면 다시 승인받아요. 응답하지 않으면 대기해요. 자동으로 삭제하지 않아요.
      </p>
    </div>
  )
}

function Result({ data, onRetryFailed }: { data: CleanupResultData; onRetryFailed: () => void }) {
  const hasFailure = data.rows.some((row) => row.status.includes('실패'))
  // 서버가 아직 실행 중이거나(백그라운드) 「실행 중」·「확인 중」인 행이 있으면 끝난 것이 아니다 — 완료 배너를 보이지 않는다(#200 3차 ③)
  const isRunning = data.running === true || data.rows.some((row) => row.status.includes('실행 중'))
  const isPending = data.running === true || data.rows.some((row) => row.status.includes('확인 중') || row.status.includes('실행 중'))
  const backend = useBackendMode()
  const rdsRow = data.rows.find((row) => row.resource === 'RDS')
  // RDS 행이 있을 때만 RDS를 말한다(가상 환경·실제 AWS 모드의 결과에는 RDS 행이 없을 수 있다)
  const rdsNote = !rdsRow
    ? '삭제 확인 중인 자원이 있어요.'
    : rdsRow.status.includes('확인 중')
      ? 'RDS는 확인 중이에요.'
      : 'RDS는 삭제 확인 완료예요.'
  const bannerTitle = isRunning
    ? `실행 중 · 끝나면 결과를 보여 줘요(${backend.label}).`
    : hasFailure
    ? '일부 삭제 완료 · 남은 자원을 확인해 주세요.'
    : isPending
      ? `확인 중 · 삭제 확인을 기다려요(${backend.label}).`
      : '정리를 마쳤어요 · 남은 자원과 비용을 확인해 주세요.'

  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">05 · 정리</p>
      <h1 className="ps-cleanup-title">삭제 결과</h1>
      <p className="ps-cleanup-subtitle">{data.project}</p>
      <StepTabs tabs={computeStepTabs('result', 'done')} />
      <div className="ps-cleanup-divider" />
      <div className="ps-cleanup-banner">
        <p className="ps-cleanup-banner-title">{bannerTitle}</p>
        <p className="ps-cleanup-banner-desc">삭제 요청만으로 완료로 표시하지 않아요. 삭제 확인 상태를 보여줘요({backend.label}).</p>
      </div>
      <p className="ps-cleanup-note">
        승인자 {data.approverName} · 승인 시간 {data.approvedAtLabel}
      </p>

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">자원별 결과</h2>
        <div className="ps-cleanup-table ps-cleanup-table--wide">
          <div className="ps-cleanup-row ps-cleanup-row--head">
            <span>자원</span>
            <span>확인 상태</span>
            <span>상세</span>
          </div>
          {data.rows.map((row) => (
            <div className="ps-cleanup-row" key={row.resource}>
              <span className="ps-cleanup-cell-strong">{row.resource}</span>
              <span data-label="확인 상태">{row.status}</span>
              <span data-label="상세" className="ps-cleanup-cell-multiline">
                {Array.isArray(row.detail) ? row.detail.map((v) => <span key={v}>{v}</span>) : row.detail}
              </span>
            </div>
          ))}
        </div>
      </section>

      <div className="ps-cleanup-info-box">
        <p className="ps-cleanup-info-box-title">남은 자원과 비용</p>
        {data.remainingCostLines.map((line) => (
          <p className="ps-cleanup-info-box-desc" key={line}>
            {line}
          </p>
        ))}
      </div>

      {isPending && <p className="ps-cleanup-footnote">{rdsNote} 확인이 끝나면 자동으로 다시 조회해요.</p>}

      {hasFailure && (
        <>
          <div className="ps-cleanup-actions">
            <button type="button" className="ps-cleanup-button-amber" onClick={onRetryFailed}>
              실패 항목 다시 시도
            </button>
          </div>
          <p className="ps-cleanup-footnote">
            실패한 자원만 다시 검토하고, 사람이 새로 승인해요. 중복으로 삭제 요청하지 않아요.
          </p>
        </>
      )}
    </div>
  )
}

function ReReview({
  data,
  onGoToReApproval,
  onBackToResult,
}: {
  data: CleanupReReviewData
  onGoToReApproval: () => void
  onBackToResult: () => void
}) {
  const backend = useBackendMode()
  const costSuffix = backend.mode === 'mock' ? ' · 예시' : '' // 금액이 예시인 것은 mock 모드뿐(다른 모드는 「계산하지 않음」)
  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">05 · 정리</p>
      <h1 className="ps-cleanup-title">실패 항목 재검토</h1>
      <p className="ps-cleanup-subtitle">{data.project}</p>
      <StepTabs tabs={computeStepTabs('reReview', 'done')} />
      <div className="ps-cleanup-divider" />
      <div className="ps-cleanup-banner">
        <p className="ps-cleanup-banner-title">재검토 필요 · 아직 다시 삭제하지 않아요.</p>
        <p className="ps-cleanup-banner-desc">실패 항목만 새 요청으로 확인해 주세요.</p>
      </div>

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">1. 다시 삭제할 대상</h2>
        <div className="ps-cleanup-table">
          <div className="ps-cleanup-row ps-cleanup-row--head">
            <span>자원</span>
            <span>다시 할 일</span>
            <span>실패 사유</span>
          </div>
          {data.retryRows.map((row) => (
            <div className="ps-cleanup-row" key={row.resource}>
              <span className="ps-cleanup-cell-strong">{row.resource}</span>
              <span data-label="다시 할 일">{row.action}</span>
              <span data-label="실패 사유">{row.reason}</span>
            </div>
          ))}
        </div>
      </section>

      <div className="ps-cleanup-info-box">
        <p className="ps-cleanup-info-box-title">먼저 권한을 확인해 주세요.</p>
        {data.permissionNoteLines.map((line) => (
          <p className="ps-cleanup-info-box-desc" key={line}>
            {line}
          </p>
        ))}
      </div>

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">2. 보존할 것</h2>
        <div className="ps-cleanup-table">
          <div className="ps-cleanup-row ps-cleanup-row--head">
            <span>백업 이름</span>
            <span>보존 기간</span>
            <span>저장 비용{costSuffix}</span>
          </div>
          <div className="ps-cleanup-row">
            <span className="ps-cleanup-cell-strong">{data.preserveRow.name}</span>
            <span data-label="보존 기간">{data.preserveRow.retention}</span>
            <span data-label={`저장 비용${costSuffix}`}>{data.preserveRow.cost}</span>
          </div>
        </div>
        {data.preserveNoteLines.map((line) => (
          <p className="ps-cleanup-note" key={line}>
            {line}
          </p>
        ))}
      </section>

      <div className="ps-cleanup-actions">
        <button type="button" className="ps-cleanup-button-amber" onClick={onGoToReApproval}>
          검토 완료 · 새 승인으로
        </button>
        <button type="button" className="ps-cleanup-button-outline" onClick={onBackToResult}>
          결과로 돌아가기
        </button>
      </div>
      <p className="ps-cleanup-footnote">요청 내용이 달라졌으므로 이전 승인은 쓰지 않아요.</p>
    </div>
  )
}

export default function CleanupPage({
  planId = MOCK_PLAN_ID,
  onNavigate,
}: {
  planId?: string
  onNavigate?: (step: StepKey) => void
}) {
  const cleanup = useCleanup(planId)
  const backupStateForTabs: BackupState = cleanup.plan.data?.backupState ?? 'idle'
  const approvalContextForBack: ApprovalContext = cleanup.approval.context
  const backend = useBackendMode()
  const deployBlocked = useStepGuard()('deploy')

  return (
    <AppLayout activeStep="cleanup" completedSteps={['start', 'design', 'deploy']} onSelectStep={onNavigate}>
      {backend.mode === 'aws-start' && (
        // 실제 배포 모드는 정리 화면을 쓰지 않는다 — 막다른 화면이 되지 않게 되돌리는 곳(배포 화면)으로 보낸다
        <div className="ps-cleanup-mode-off" role="note">
          <p className="ps-cleanup-mode-off-text">{CLEANUP_OFF_IN_AWS_START}</p>
          <button
            type="button"
            className="ps-cleanup-button-outline"
            disabled={!onNavigate || deployBlocked !== null}
            onClick={() => onNavigate?.('deploy')}
          >
            배포 화면에서 되돌리기 ›
          </button>
          {deployBlocked && <p className="ps-cleanup-mode-off-text">{deployBlocked}</p>}
        </div>
      )}
      <div className="ps-cleanup-layout">
        {cleanup.subStep === 'plan' &&
          (cleanup.plan.data ? (
            <PlanAndBackup
              tabs={computeStepTabs('plan', backupStateForTabs)}
              data={cleanup.plan.data}
              backupActionStatus={cleanup.backup.status}
              backupActionError={cleanup.backup.error}
              onBackupAction={cleanup.backup.create}
              onContinueToApproval={() => cleanup.goToApproval('initial')}
            />
          ) : (
            <LoadingOrError status={cleanup.plan.status} label="정리 계획" />
          ))}

        {(cleanup.subStep === 'approval' || cleanup.subStep === 'reApproval') &&
          (cleanup.approval.data ? (
            <Approval
              tabs={computeStepTabs(cleanup.subStep, backupStateForTabs)}
              data={cleanup.approval.data}
              submitStatus={cleanup.approval.submitStatus}
              submitError={cleanup.approval.submitError}
              checked={cleanup.approval.checked}
              onToggleChecked={cleanup.approval.toggleChecked}
              onApprove={cleanup.approval.approve}
              onHold={cleanup.approval.hold}
              onResumeReview={cleanup.approval.resume}
              onBack={approvalContextForBack === 'retry' ? cleanup.goToReReview : cleanup.goToPlan}
            />
          ) : (
            <LoadingOrError status={cleanup.approval.status} label="승인 정보" />
          ))}

        {cleanup.subStep === 'result' &&
          (cleanup.result.data ? (
            <Result data={cleanup.result.data} onRetryFailed={cleanup.goToReReview} />
          ) : (
            <LoadingOrError status={cleanup.result.status} label="삭제 결과" />
          ))}

        {cleanup.subStep === 'reReview' &&
          (cleanup.reReview.data ? (
            <ReReview
              data={cleanup.reReview.data}
              onGoToReApproval={() => cleanup.goToApproval('retry')}
              onBackToResult={cleanup.goToResult}
            />
          ) : (
            <LoadingOrError status={cleanup.reReview.status} label="재검토 정보" />
          ))}

        <InfoRail />
      </div>
    </AppLayout>
  )
}
