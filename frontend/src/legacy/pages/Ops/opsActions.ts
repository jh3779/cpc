// 운영 상태(읽기 전용)를 실제 서버의 `GET /api/ops/status`에서 가져온다. engine·aws 모드에서만 값이 있고, mock 모드는 서버가 409로 거절한다.

import { ApiError } from '../../../lib/apiClient'
import { getOpsStatus } from '../../../lib/serverGuardApi'
import type { OpsStatusResponse } from '../../../lib/serverGuardApi'
import { MOCK_PLAN_ID } from '../Deploy/deploy.mock'

export class OpsActionError extends Error {}

// 설계를 거치지 않아 계획 ID가 없으면 정리 화면(`CleanupPage`)과 **같은** 기본값을 쓴다 — 다르면 engine 모드에서 두 화면이 서로 다른 가상 환경을 본다.
export async function fetchOpsStatus(planId?: string): Promise<OpsStatusResponse> {
  try {
    return await getOpsStatus(planId ?? MOCK_PLAN_ID)
  } catch (error) {
    throw error instanceof ApiError ? new OpsActionError(error.message) : error
  }
}
