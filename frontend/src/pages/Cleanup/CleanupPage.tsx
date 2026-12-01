import { useState } from 'react'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import type {
  BackupState,
  CleanupApprovalData,
  CleanupStepTab,
  CleanupSubStep,
} from '../../types/cleanup'
import {
  MOCK_CLEANUP_APPROVAL,
  MOCK_CLEANUP_PLAN,
  MOCK_CLEANUP_REREVIEW,
  MOCK_CLEANUP_RESULT,
  MOCK_CLEANUP_RETRY_APPROVAL,
} from './cleanup.mock'
import './CleanupPage.css'

function computeStepTabs(subStep: CleanupSubStep, backupState: BackupState): CleanupStepTab[] {
  const pastPlan = subStep !== 'plan'
  const targetDone = pastPlan || backupState === 'done'
  const backupCurrent = subStep === 'plan' && backupState === 'done'
  const backupDone = pastPlan

  return [
    {
      key: 'target',
      title: '01 대상 확인',
      status: targetDone ? 'done' : 'current',
    },
    {
      key: 'backup',
      title: '02 백업',
      status: backupDone ? 'done' : backupCurrent ? 'current' : 'upcoming',
    },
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
    {
      key: 'result',
      title: '04 결과',
      status: subStep === 'result' ? 'current' : 'upcoming',
    },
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
        <p className="ps-cleanup-rail-note-title">화면 흐름을 보는 시안</p>
        <p className="ps-cleanup-rail-note-desc">실제 AWS 작업은 없어요. 금액과 승인 기록은 예시예요.</p>
      </div>
    </aside>
  )
}

function PlanAndBackup({
  tabs,
  backupState,
  onCreateBackup,
  onRetryBackup,
  onContinueToApproval,
}: {
  tabs: CleanupStepTab[]
  backupState: BackupState
  onCreateBackup: () => void
  onRetryBackup: () => void
  onContinueToApproval: () => void
}) {
  const data = MOCK_CLEANUP_PLAN

  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">04 · 정리</p>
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
              <span>{row.plan}</span>
              <span>{row.status}</span>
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
            <span>저장 비용 · 예시</span>
          </div>
          {data.backupTargets.map((row) => (
            <div className="ps-cleanup-row" key={row.target}>
              <span className="ps-cleanup-cell-strong">{row.target}</span>
              <span>{row.retention}</span>
              <span>{row.cost}</span>
            </div>
          ))}
        </div>
        {backupState === 'idle' && (
          <div className="ps-cleanup-info-box">
            <p className="ps-cleanup-info-box-title">백업 전 · 아직 사본이 없어요.</p>
            <p className="ps-cleanup-info-box-desc">먼저 백업을 만들고 완료 상태를 확인해 주세요.</p>
          </div>
        )}
        {backupState === 'failed' && (
          <div className="ps-cleanup-info-box">
            <p className="ps-cleanup-info-box-title">백업 실패 · 아직 사본이 없어요.</p>
            <p className="ps-cleanup-info-box-desc">백업 권한을 확인하지 못했어요. 권한을 확인한 뒤 다시 시도해 주세요.</p>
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
        {backupState === 'idle' && (
          <>
            <button type="button" className="ps-cleanup-button-amber" onClick={onCreateBackup}>
              백업 만들기
            </button>
            <button type="button" className="ps-cleanup-button-disabled" disabled>
              삭제 전 최종 확인
            </button>
          </>
        )}
        {backupState === 'failed' && (
          <>
            <button type="button" className="ps-cleanup-button-amber" onClick={onRetryBackup}>
              다시 시도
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
  held,
  checked,
  onToggleChecked,
  onApprove,
  onHold,
  onResumeReview,
  onBack,
}: {
  tabs: CleanupStepTab[]
  data: CleanupApprovalData
  held: boolean
  checked: boolean
  onToggleChecked: () => void
  onApprove: () => void
  onHold: () => void
  onResumeReview: () => void
  onBack: () => void
}) {
  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">04 · 정리</p>
      <h1 className="ps-cleanup-title">사람 승인</h1>
      <p className="ps-cleanup-subtitle">{data.project}</p>
      <StepTabs tabs={tabs} />
      <div className="ps-cleanup-divider" />
      <div className="ps-cleanup-banner">
        <p className="ps-cleanup-banner-title">
          {held ? '보류 중 · 삭제를 시작하지 않았어요.' : '승인 대기 · 사람이 승인하면 삭제를 시작해요.'}
        </p>
      </div>

      <section className="ps-cleanup-section">
        <h2 className="ps-cleanup-section-title">1. 백업 확인 완료</h2>
        <div className="ps-cleanup-table">
          <div className="ps-cleanup-row ps-cleanup-row--head">
            <span>백업 이름</span>
            <span>보존 기간</span>
            <span>저장 비용 · 예시</span>
          </div>
          <div className="ps-cleanup-row">
            <span className="ps-cleanup-cell-strong">{data.backupRow.name}</span>
            <span>{data.backupRow.retention}</span>
            <span>{data.backupRow.cost}</span>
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
              <span className="ps-cleanup-cell-multiline">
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

      {!held ? (
        <div className="ps-cleanup-approval-box">
          <label className="ps-cleanup-checkbox">
            <input type="checkbox" checked={checked} onChange={onToggleChecked} />
            <span>{data.checklistLabel}</span>
          </label>
          <p className="ps-cleanup-note">체크는 확인만 해요. 아래 최종 승인 버튼을 눌러야 시작해요.</p>
          <div className="ps-cleanup-actions">
            <button type="button" className="ps-cleanup-button-primary" disabled={!checked} onClick={onApprove}>
              승인하고 삭제 시작
            </button>
            <button type="button" className="ps-cleanup-button-outline" onClick={onHold}>
              보류
            </button>
            <button type="button" className="ps-cleanup-button-outline" onClick={onBack}>
              돌아가기
            </button>
          </div>
        </div>
      ) : (
        <div className="ps-cleanup-approval-box">
          <p className="ps-cleanup-note">보류했어요. 승인 전까지 기다릴게요.</p>
          <div className="ps-cleanup-actions">
            <button type="button" className="ps-cleanup-button-amber" onClick={onResumeReview}>
              승인 검토 재개
            </button>
            <button type="button" className="ps-cleanup-button-outline" onClick={onBack}>
              돌아가기
            </button>
          </div>
        </div>
      )}
      <p className="ps-cleanup-footnote">
        요청 내용이 바뀌면 다시 승인받아요. 응답하지 않으면 대기해요. 자동으로 삭제하지 않아요.
      </p>
    </div>
  )
}

function Result({ onRetryFailed }: { onRetryFailed: () => void }) {
  const data = MOCK_CLEANUP_RESULT

  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">04 · 정리</p>
      <h1 className="ps-cleanup-title">삭제 결과</h1>
      <p className="ps-cleanup-subtitle">{data.project}</p>
      <StepTabs tabs={computeStepTabs('result', 'done')} />
      <div className="ps-cleanup-divider" />
      <div className="ps-cleanup-banner">
        <p className="ps-cleanup-banner-title">일부 삭제 완료 · 남은 자원을 확인해 주세요.</p>
        <p className="ps-cleanup-banner-desc">삭제 요청만으로 완료로 표시하지 않아요. 실제 삭제 확인 상태를 보여줘요.</p>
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
              <span>{row.status}</span>
              <span className="ps-cleanup-cell-multiline">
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

      <div className="ps-cleanup-actions">
        <button type="button" className="ps-cleanup-button-amber" onClick={onRetryFailed}>
          실패 항목 다시 시도
        </button>
      </div>
      <p className="ps-cleanup-footnote">
        실패한 EBS만 다시 검토하고, 사람이 새로 승인해요. RDS는 확인 중이에요. 중복으로 삭제 요청하지 않아요.
      </p>
    </div>
  )
}

function ReReview({ onGoToReApproval, onBackToResult }: { onGoToReApproval: () => void; onBackToResult: () => void }) {
  const data = MOCK_CLEANUP_REREVIEW

  return (
    <div className="ps-cleanup-doc">
      <p className="ps-cleanup-eyebrow">04 · 정리</p>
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
              <span>{row.action}</span>
              <span>{row.reason}</span>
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
            <span>저장 비용 · 예시</span>
          </div>
          <div className="ps-cleanup-row">
            <span className="ps-cleanup-cell-strong">{data.preserveRow.name}</span>
            <span>{data.preserveRow.retention}</span>
            <span>{data.preserveRow.cost}</span>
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

export default function CleanupPage({ onNavigate }: { onNavigate?: (step: StepKey) => void }) {
  const [subStep, setSubStep] = useState<CleanupSubStep>('plan')
  const [backupState, setBackupState] = useState<BackupState>('idle')
  const [held, setHeld] = useState(false)
  const [checked, setChecked] = useState(false)

  const tabs = computeStepTabs(subStep, backupState)

  return (
    <AppLayout
      activeStep="cleanup"
      completedSteps={['start', 'design', 'deploy']}
      onSelectStep={onNavigate}
    >
      <div className="ps-cleanup-layout">
        {subStep === 'plan' && (
          <PlanAndBackup
            tabs={tabs}
            backupState={backupState}
            onCreateBackup={() => setBackupState('failed')}
            onRetryBackup={() => setBackupState('done')}
            onContinueToApproval={() => {
              setHeld(false)
              setChecked(false)
              setSubStep('approval')
            }}
          />
        )}
        {subStep === 'approval' && (
          <Approval
            tabs={tabs}
            data={MOCK_CLEANUP_APPROVAL}
            held={held}
            checked={checked}
            onToggleChecked={() => setChecked((v) => !v)}
            onApprove={() => setSubStep('result')}
            onHold={() => setHeld(true)}
            onResumeReview={() => setHeld(false)}
            onBack={() => {
              setBackupState('done')
              setSubStep('plan')
            }}
          />
        )}
        {subStep === 'result' && <Result onRetryFailed={() => setSubStep('reReview')} />}
        {subStep === 'reReview' && (
          <ReReview
            onGoToReApproval={() => {
              setHeld(false)
              setChecked(false)
              setSubStep('reApproval')
            }}
            onBackToResult={() => setSubStep('result')}
          />
        )}
        {subStep === 'reApproval' && (
          <Approval
            tabs={tabs}
            data={MOCK_CLEANUP_RETRY_APPROVAL}
            held={held}
            checked={checked}
            onToggleChecked={() => setChecked((v) => !v)}
            onApprove={() => setSubStep('result')}
            onHold={() => setHeld(true)}
            onResumeReview={() => setHeld(false)}
            onBack={() => setSubStep('reReview')}
          />
        )}
        <InfoRail />
      </div>
    </AppLayout>
  )
}
