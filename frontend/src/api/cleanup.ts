// "정리" 화면이 실제 서버와 연결될 때 쓰는 API 계약.
// `deploy.ts`(가짜 Promise로 mock을 흉내)와 달리, 이 파일은 진짜 `fetch`(apiGet/apiPost)로
// `code/server_guard`의 FastAPI 서버(`api.py`)가 돌려주는 `/api/cleanup/*` 엔드포인트를 그대로 부른다.
// engine·aws 모드는 그 엔드포인트들이 백업·승인 게이트·실행기를 실제로 거치고, mock 모드만 메모리 상태의 스텁이다
// (aws-start 모드는 정리 화면을 닫고 409로 답한다). 응답 모양은 모드와 관계없이 같아 이 파일과 훅은 그대로 쓴다.
//
// 엔드포인트 (백엔드 대응 모듈)
//   GET  /api/cleanup/:planId                         → fetchCleanupPlan        (대상 확인 + 백업 상태)
//   POST /api/cleanup/:planId/backup                   → createCleanupBackup    (backup.py DbBackupVerifier)
//   GET  /api/cleanup/:planId/approval?context=        → fetchCleanupApproval   (최초 승인 · 재승인 공용)
//   POST /api/cleanup/:planId/approval?context=        → submitCleanupApproval  (gate.py evaluate_delete)
//   GET  /api/cleanup/:planId/result                   → fetchCleanupResult     (executor.py execute_delete 결과)
//   GET  /api/cleanup/:planId/retry-review              → fetchCleanupRetryReview

import { apiGet, apiPost, ApiError } from '../lib/apiClient'
import { freshBackendGuard } from '../hooks/useBackendMode'
import type {
  BackupState,
  CleanupApprovalData,
  CleanupApprovalFlowState,
  CleanupPlanData,
  CleanupReReviewData,
  CleanupResultData,
} from '../types/cleanup'

export class CleanupApiError extends Error {
  code: string

  constructor(message: string, code: string) {
    super(message)
    this.code = code
  }
}

function toCleanupError(error: unknown, code: string): CleanupApiError {
  const message = error instanceof ApiError ? error.message : '알 수 없는 오류가 발생했어요.'
  return new CleanupApiError(message, code)
}

export type CleanupPlanResponse = CleanupPlanData & {
  backupState: BackupState
  approvalState: CleanupApprovalFlowState
}

export async function fetchCleanupPlan(planId: string): Promise<CleanupPlanResponse> {
  try {
    return await apiGet<CleanupPlanResponse>(`/api/cleanup/${encodeURIComponent(planId)}`)
  } catch (error) {
    throw toCleanupError(error, 'plan_fetch_failed')
  }
}

export async function createCleanupBackup(planId: string): Promise<CleanupPlanResponse> {
  try {
    const guard = await freshBackendGuard() // 백업은 실제 스냅샷을 만들 수 있다 — 직전에 서버 모드를 다시 받아 함께 보낸다
    return await apiPost<CleanupPlanResponse>(`/api/cleanup/${encodeURIComponent(planId)}/backup`, guard)
  } catch (error) {
    throw toCleanupError(error, 'backup_failed')
  }
}

export type ApprovalContext = 'initial' | 'retry'

export type CleanupApprovalResponse = CleanupApprovalData & { held: boolean }

export async function fetchCleanupApproval(
  planId: string,
  context: ApprovalContext,
): Promise<CleanupApprovalResponse> {
  try {
    return await apiGet<CleanupApprovalResponse>(
      `/api/cleanup/${encodeURIComponent(planId)}/approval?context=${context}`,
    )
  } catch (error) {
    throw toCleanupError(error, 'approval_fetch_failed')
  }
}

export type ApprovalAction = 'approve' | 'hold' | 'resume'

export async function submitCleanupApproval(
  planId: string,
  action: ApprovalAction,
  context: ApprovalContext,
  checked: boolean,
): Promise<CleanupApprovalResponse> {
  try {
    const guard = action === 'approve' ? await freshBackendGuard() : {} // 승인 직전에 서버 모드를 다시 받아 함께 보낸다
    return await apiPost<CleanupApprovalResponse>(
      `/api/cleanup/${encodeURIComponent(planId)}/approval?context=${context}`,
      { action, checked, ...guard },
    )
  } catch (error) {
    throw toCleanupError(error, 'approval_submit_failed')
  }
}

export async function fetchCleanupResult(planId: string): Promise<CleanupResultData> {
  try {
    return await apiGet<CleanupResultData>(`/api/cleanup/${encodeURIComponent(planId)}/result`)
  } catch (error) {
    throw toCleanupError(error, 'result_fetch_failed')
  }
}

export async function fetchCleanupRetryReview(planId: string): Promise<CleanupReReviewData> {
  try {
    return await apiGet<CleanupReReviewData>(`/api/cleanup/${encodeURIComponent(planId)}/retry-review`)
  } catch (error) {
    throw toCleanupError(error, 'retry_review_fetch_failed')
  }
}
