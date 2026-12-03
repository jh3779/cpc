// 04 운영 화면의 조치(D-089) — 서버(`GET /api/ops/:planId/actions`)가 정한 대상만 그린다. 화면은 대상을 계산하지 않는다.

export type OpsTarget = {
  id: string
  name: string
}

// 서버 응답 그대로. 예전 서버에는 없는 필드가 있을 수 있어 화면은 `normalizeOpsActions`를 거친 값을 쓴다.
export type OpsActionsResponse = {
  mode: 'engine' | 'aws'
  cleanup_candidates?: OpsTarget[]
  expiry_not_proposed?: OpsTarget[]
}

export type OpsActionsData = {
  cleanupCandidates: OpsTarget[]
  expiryNotProposed: OpsTarget[]
}

export function normalizeOpsActions(raw: OpsActionsResponse): OpsActionsData {
  return {
    cleanupCandidates: raw.cleanup_candidates ?? [],
    expiryNotProposed: raw.expiry_not_proposed ?? [],
  }
}
