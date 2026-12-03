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
  stoppable?: OpsTarget[]
  stop_blocked_reason?: string | null
  restartable?: OpsTarget[]
  start_blocked_reason?: string | null
  retention_targets?: OpsTarget[]
  retention_blocked_reason?: string | null
  retention_days?: number
  retention_summary?: string
}

// 로그 그룹 보존 기간 설정(되돌릴 수 없음). 기간과 실행 조건 문구는 서버(실행기의 정의)가 준 값만 쓴다 — 화면이 따로 적지 않는다.
export type OpsRetention = {
  targets: OpsTarget[]
  blockedReason: string | null
  days: number
  summary: string // 「되돌릴 수 없음」과 실행 조건이 담긴 서버 문구
}

export type OpsActionsData = {
  cleanupCandidates: OpsTarget[]
  expiryNotProposed: OpsTarget[]
  stoppable: OpsTarget[] // 예전 서버(필드 없음)는 빈 목록 — 조치 버튼을 그리지 않는다
  stopBlockedReason: string | null
  restartable: OpsTarget[] // 「다시 시작」은 서버가 이 목록에 넣은 서버에만 그린다(이 백엔드가 중지한 서버 — 화면이 짐작하지 않는다)
  startBlockedReason: string | null
  retention: OpsRetention | null // 예전 서버(필드 없음)는 null — 기간·조건 문구 없이 되돌릴 수 없는 버튼을 그리지 않는다
}

function normalizeRetention(raw: OpsActionsResponse): OpsRetention | null {
  if (typeof raw.retention_days !== 'number' || !raw.retention_summary) return null
  return {
    targets: raw.retention_targets ?? [],
    blockedReason: raw.retention_blocked_reason ?? null,
    days: raw.retention_days,
    summary: raw.retention_summary,
  }
}

export function normalizeOpsActions(raw: OpsActionsResponse): OpsActionsData {
  return {
    cleanupCandidates: raw.cleanup_candidates ?? [],
    expiryNotProposed: raw.expiry_not_proposed ?? [],
    stoppable: raw.stoppable ?? [],
    stopBlockedReason: raw.stop_blocked_reason ?? null,
    restartable: raw.restartable ?? [],
    startBlockedReason: raw.start_blocked_reason ?? null,
    retention: normalizeRetention(raw),
  }
}

export type OpsActionVerb = 'stop' | 'start' | 'retention'

// `POST /api/ops/:planId/:verb`의 응답. `ok`는 서버의 실행기가 EXECUTED라고 한 때만 참이다 — 화면은 이 값만으로 성공을 말한다.
export type OpsActionResult = {
  resource_id: string
  action: string
  outcome: string
  code: string
  ok: boolean
  status: string
  detail: string
}
