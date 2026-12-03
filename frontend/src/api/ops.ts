// 04 운영 화면의 조치(D-089)가 쓰는 API. 읽기 전용 현황(`GET /api/ops/status`)은 `pages/Ops/opsActions.ts`가 맡고,
// 이 파일은 조치 대상 조회를 맡는다.
//
// 엔드포인트
//   GET  /api/ops/:planId/actions   → fetchOpsActions   (정리 제안·만료 표시 — 서버가 정한 대상)

import { apiGet, ApiError } from '../lib/apiClient'
import { MOCK_PLAN_ID } from '../pages/Deploy/deploy.mock'
import { normalizeOpsActions } from '../types/opsActions'
import type { OpsActionsData, OpsActionsResponse } from '../types/opsActions'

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
