// "정리" 화면(대상 확인·백업 → 사람 승인 → 결과 → 실패 항목 재검토·재승인)이 그리는 데이터 모양.
// 지금은 컴포넌트·스타일만 먼저 만드는 단계라 전부 cleanup.mock.ts 값을 그대로 쓰고, 화면 안
// 로컬 상태(useState)로 단계를 넘긴다. 서버 연동(hook·api)은 Deploy 화면처럼 다음 단계에서 붙인다.

export type CleanupSubStep = 'plan' | 'approval' | 'result' | 'reReview' | 'reApproval'

export type CleanupStepTabStatus = 'current' | 'done' | 'upcoming'

export type CleanupStepTabKey = 'target' | 'backup' | 'approval' | 'result'

export type CleanupStepTab = {
  key: CleanupStepTabKey
  title: string
  status: CleanupStepTabStatus
}

// --- 01 대상 확인 · 02 백업 (한 화면 "계획과 백업") ---

export type CleanupResourceRow = {
  name: string
  plan: string
  status: string
}

export type CleanupBackupTargetRow = {
  target: string
  retention: string
  cost: string
}

export type BackupState = 'idle' | 'loading' | 'failed' | 'done'

export type CleanupPlanData = {
  project: string
  overdue: boolean
  resources: CleanupResourceRow[]
  backupTargets: CleanupBackupTargetRow[]
  backupName: string
  backupRetentionLabel: string
}

// --- 03 사람 승인 (최초 승인 · 재승인 공용) ---

export type ApprovalBannerState = 'pending' | 'held'

export type CleanupApprovalResourceLine = {
  label: string
  value: string | string[]
}

export type CleanupApprovalData = {
  project: string
  backupRow: { name: string; retention: string; cost: string }
  deleteSection: CleanupApprovalResourceLine[]
  costNoteLines: string[]
  checklistLabel: string
}

// --- 04 결과 ---

export type CleanupResultRow = {
  resource: string
  status: string
  detail: string | string[]
}

export type CleanupResultData = {
  project: string
  approverName: string
  approvedAtLabel: string
  rows: CleanupResultRow[]
  remainingCostLines: string[]
}

// --- 실패 항목 재검토 ---

export type CleanupRetryRow = {
  resource: string
  action: string
  reason: string
}

export type CleanupReReviewData = {
  project: string
  retryRows: CleanupRetryRow[]
  permissionNoteLines: string[]
  preserveRow: { name: string; retention: string; cost: string }
  preserveNoteLines: string[]
}
