// "정리" 화면(대상 확인·백업 → 사람 승인 → 결과 → 실패 항목 재검토·재승인)이 그리는 데이터 모양.
// api/cleanup.ts(진짜 fetch) + hooks/useCleanup.ts가 code/server_guard의 /api/cleanup/* 스텁에서
// 이 모양대로 데이터를 받아온다. 컴포넌트는 훅이 주는 값만 그린다(Deploy 화면과 같은 구조).

export type AsyncStatus = 'idle' | 'loading' | 'success' | 'error'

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
  id?: string | null // 자원 ID(engine·aws) — 운영 화면의 대상과 맞춰 보는 데 쓴다. 모의 응답·예전 서버에는 없다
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

// 서버가 plan_id별로 기억하는 승인 진행 상태 — 새로고침·재진입 때 어느 화면으로 돌아갈지 이걸로 정한다.
export type CleanupApprovalFlowState = 'pending' | 'held' | 'approved'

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
  running?: boolean // 서버의 백그라운드 실행(실제 AWS 모드)이 아직 끝나지 않았다 — 참인 동안 화면은 결과를 다시 묻는다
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
