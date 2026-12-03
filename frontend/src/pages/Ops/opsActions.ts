// 운영 상태(읽기 전용)를 실제 서버의 `GET /api/ops/status`에서 가져온다. engine·aws 모드에서만 값이 있고, mock 모드는 서버가 409로 거절한다.

import { ApiError } from '../../lib/apiClient'
import { getOpsStatus } from '../../lib/serverGuardApi'
import type { OpsStatusResponse } from '../../lib/serverGuardApi'

export class OpsActionError extends Error {}

export async function fetchOpsStatus(planId?: string): Promise<OpsStatusResponse> {
  try {
    return await getOpsStatus(planId || 'ops-view')
  } catch (error) {
    throw error instanceof ApiError ? new OpsActionError(error.message) : error
  }
}
