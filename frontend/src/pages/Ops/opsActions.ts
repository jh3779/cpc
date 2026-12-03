// 운영 상태 조회를 실제 서버(lib/serverGuardApi.ts)에 호출한다.
// 백엔드 api.py에는 지금 /api/ops/status 엔드포인트가 아직 없어서 서버가 404를 돌려줄 수 있다
// (ApiError로 잡혀 OpsActionError로 바뀐다) — deployActions.ts와 같은 상황·같은 패턴이다.

import { ApiError } from '../../lib/apiClient'
import { getOpsStatus } from '../../lib/serverGuardApi'
import type { OpsStatusResponse } from '../../lib/serverGuardApi'

export class OpsActionError extends Error {}

export async function fetchOpsStatus(planId: string): Promise<OpsStatusResponse> {
  if (!planId) {
    throw new OpsActionError('계획 ID가 없어요. 설계서를 먼저 확정해 주세요.')
  }
  try {
    return await getOpsStatus(planId)
  } catch (error) {
    throw error instanceof ApiError ? new OpsActionError(error.message) : error
  }
}
