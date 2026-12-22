// 04 운영 화면의 조치(D-089)가 쓰는 API. 읽기 전용 현황(`GET /api/ops/status`)은 `legacy/pages/Ops/opsActions.ts`가 맡고,
// 이 파일은 조치 대상 조회를 맡는다.
//
// 엔드포인트
//   GET  /api/ops/:planId/actions    → fetchOpsActions   (정리 제안·만료 표시·중지·다시 시작·보존 기간 대상 — 서버가 정한 대상)
//   POST /api/ops/:planId/stop       → runOpsAction('stop')      (서버 하나 중지 — 승인 → 중지 직전 재확인 → 실행기 → 감사)
//   POST /api/ops/:planId/start      → runOpsAction('start')     (이 백엔드가 중지한 서버 다시 시작 — 같은 순서)
//   POST /api/ops/:planId/retention  → runOpsAction('retention') (로그 그룹 보존 기간 설정, 되돌릴 수 없음 — 승인 → 쓰기 직전 재확인 → 실행기 → 감사)

import { apiGet, apiPost, ApiError } from '../lib/apiClient'
import { freshBackendGuard } from '../hooks/useBackendMode'
import { MOCK_PLAN_ID } from '../legacy/pages/Deploy/deploy.mock'
import { normalizeOpsActions } from '../types/opsActions'
import type { OpsActionResult, OpsActionsData, OpsActionsResponse, OpsActionVerb } from '../types/opsActions'

export class OpsApiError extends Error {}

// 계획 ID가 없으면 운영 현황·정리 화면과 **같은** 기본값을 쓴다 — 다르면 engine 모드에서 서로 다른 가상 환경을 본다.
function planPath(planId: string | undefined): string {
  return `/api/ops/${encodeURIComponent(planId ?? MOCK_PLAN_ID)}`
}

export async function fetchOpsActions(planId?: string): Promise<OpsActionsData> {
  try {
    return normalizeOpsActions(await apiGet<OpsActionsResponse>(`${planPath(planId)}/actions`))
  } catch (error) {
    throw error instanceof ApiError ? new OpsApiError(error.message) : error
  }
}

// 실제 서버를 바꾸는 요청 — 직전에 서버 모드·인스턴스를 다시 받아 함께 보낸다(서버도 다르면 409로 거부한다).
export async function runOpsAction(planId: string | undefined, verb: OpsActionVerb, resourceId: string, checked: boolean): Promise<OpsActionResult> {
  try {
    const guard = await freshBackendGuard()
    return await apiPost<OpsActionResult>(`${planPath(planId)}/${verb}`, { resource_id: resourceId, checked, ...guard })
  } catch (error) {
    throw error instanceof ApiError ? new OpsApiError(error.message) : error
  }
}
