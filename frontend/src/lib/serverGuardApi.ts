// `code/server_guard/src/server_guard/api.py`의 응답 모양과 1:1로 맞춘 타입·호출 함수.
// 백엔드 필드명(snake_case)을 그대로 쓴다 — 화면이 바로 쓰는 모양으로 바꾸는 건 각 화면의 adapter가 한다.
import { apiGet, apiPost } from './apiClient'

export type Evidence = {
  field: string
  path: string
  value: string
  source: string
}

export type Needs = {
  db: string
  db_engine: string
  storage: string
}

export type ProjectProfile = {
  project: string
  kind: string
  runtime: string
  framework: string
  entry: string
  port: number | string
  needs: Needs
  evidence: Evidence[]
}

export type AnalyzeResponse = {
  profile: ProjectProfile
  design_text: string
}

export function analyzeProject(folder: string): Promise<AnalyzeResponse> {
  return apiPost<AnalyzeResponse>('/api/analyze', { folder })
}

export type ResourceSpecOut = {
  kind: string
  name: string | null
  params: Record<string, unknown>
}

export type PrepareResponse = {
  ok: boolean
  code: string
  plan_id: string | null
  digest: string | null
  request_text: string | null
  specs: ResourceSpecOut[] | null
  gate_verdict: 'ALLOW' | 'HOLD' | 'DENY' | null
  gate_code: string | null
  gate_reasons: string[] | null
}

export function prepareDesign(
  profile: ProjectProfile,
  designText: string,
  owner: string,
  purpose: string,
): Promise<PrepareResponse> {
  return apiPost<PrepareResponse>('/api/design/prepare', {
    profile,
    design_text: designText,
    owner,
    purpose,
  })
}

// 백엔드에 아직 없는 엔드포인트: /api/deploy/aws/connect, /api/deploy/approval/submit.
// 백엔드에 추가되면 이 두 함수의 경로·모양은 그대로 맞는다(설계 당시 함께 정한 요청/응답 모양).

export type AwsConnectResponse = { connected: boolean }

export function connectAwsRole(planId: string, roleArn: string): Promise<AwsConnectResponse> {
  return apiPost<AwsConnectResponse>('/api/deploy/aws/connect', { plan_id: planId, role_arn: roleArn })
}

export type ApprovalSubmitResponse = {
  verdict: 'ALLOW' | 'HOLD' | 'DENY'
  status: string
  created: string[]
  error: string | null
}

export function submitDeployApproval(planId: string, feeConfirmed: boolean): Promise<ApprovalSubmitResponse> {
  return apiPost<ApprovalSubmitResponse>('/api/deploy/approval/submit', {
    plan_id: planId,
    fee_confirmed: feeConfirmed,
  })
}

// 백엔드에 아직 없는 엔드포인트: /api/ops/status (위 두 함수와 같은 상황).
// "04 운영" 화면이 보여주는 접속 확인·서버 상태·남은 기간은 모두 이 엔드포인트가 조회해 줘야 하는
// 값이라, 백엔드가 추가되면 이 함수의 경로·모양이 그대로 맞도록 먼저 설계해 둔다.

export type OpsServerState = 'running' | 'stopped' | 'unknown'

export type OpsStatusResponse = {
  reachable: boolean
  server_state: OpsServerState
  ttl_days: number
  elapsed_days: number
  test_url: string | null
}

export function getOpsStatus(planId: string): Promise<OpsStatusResponse> {
  return apiGet<OpsStatusResponse>(`/api/ops/status?plan_id=${encodeURIComponent(planId)}`)
}
