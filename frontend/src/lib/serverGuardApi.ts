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
  source_url?: string | null // GitHub로 시작한 공개 저장소의 주소(설계 화면의 앱 실행 칸에 미리 채운다)
  source_commit?: string | null // 그 분석의 커밋 — 같은 저장소로 앱 실행을 넣으면 이 커밋으로 승인·배포한다
  origin?: 'github' // 화면 쪽 표시: GitHub에서 고른 저장소의 분석(서버 응답에는 없다)
}

export type GithubRepo = {
  full_name: string
  private: boolean
  html_url: string
  updated_at: string
  description: string
}

export type GithubRepoList = { signed_in: boolean; repos: GithubRepo[]; truncated?: boolean }

// 로그인했으면 그 사람이 접근할 수 있는 저장소(비공개 포함), 아니면 계정 이름의 공개 저장소(D-092 초안).
export function listGithubRepos(user?: string): Promise<GithubRepoList> {
  const query = user ? `?user=${encodeURIComponent(user)}` : ''
  return apiGet<GithubRepoList>(`/api/github/repos${query}`)
}

export function analyzeProject(folder: string): Promise<AnalyzeResponse> {
  return apiPost<AnalyzeResponse>('/api/analyze', { folder })
}

export type ResourceSpecOut = {
  kind: string
  name: string | null
  params: Record<string, unknown>
}

// 설계를 준비하며 만든 시작용 IAM 템플릿 — api.py `StartTemplateOut`과 같은 필드(DEC-022 시험이 대조)
export type StartTemplateOut = {
  filename: string
  sha256: string
  download_path: string
  console_url: string
  stack_name: string
  tester_console_url: string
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
  start_template: StartTemplateOut | null
  start_template_error: string | null
}

export function prepareDesign(
  profile: ProjectProfile,
  designText: string,
  owner: string,
  purpose: string,
  appSource?: string, // 앱 실행(R2): 공개 GitHub 저장소 주소 — 주면 서버가 분석 결과로 서버의 시작 스크립트를 설계에 넣는다
  appCommit?: string, // 그 저장소를 GitHub로 분석했으면 분석한 커밋 — 서버가 이 커밋으로 고정한다
): Promise<PrepareResponse> {
  return apiPost<PrepareResponse>('/api/design/prepare', {
    profile,
    design_text: designText,
    owner,
    purpose,
    ...(appSource ? { app_source: appSource } : {}),
    ...(appSource && appCommit ? { app_commit: appCommit } : {}),
  })
}

// 실제 배포 모드의 연결 확인 항목(서버가 AWS를 읽기만 해서 본 결과). unchecked = 이번에 읽지 않음(승인 때 AWS가 확인하거나 앞 단계가 막힘)
export type ConnectCheck = {
  key: string
  label: string
  status: 'ok' | 'fail' | 'unchecked'
  detail: string
  help?: string | null // 무엇을 하면 되는지
  link?: string | null // 고칠 곳(AWS 콘솔 페이지)
}

export type AwsConnectResponse = { connected: boolean; checks?: ConnectCheck[] }

export function connectAwsRole(planId: string, roleArn: string): Promise<AwsConnectResponse> {
  return apiPost<AwsConnectResponse>('/api/deploy/aws/connect', { plan_id: planId, role_arn: roleArn })
}

// 실제 배포 모드: ARN을 붙여 넣지 않고 이 서버의 시작용 역할로 연결한다(서버가 정해 둔 역할이 없으면 400).
export function connectServerRole(planId: string): Promise<AwsConnectResponse> {
  return apiPost<AwsConnectResponse>('/api/deploy/aws/connect', { plan_id: planId, use_server_role: true })
}

export type DeployApprovalAction = 'approve' | 'hold' | 'resume'

export type ApprovalSubmitResponse = {
  verdict: 'ALLOW' | 'HOLD' | 'DENY' | null // hold·resume 응답에는 아직 판정이 없다
  held: boolean
  status: string
  created: string[]
  error: string | null
}

// `digest`는 설계 준비 때 서버가 돌려준 지문 전체를 그대로 되돌려 보낸다 — 서버가 "승인 대상이 정말
// 이 계획 내용인지" 확인할 수 있게 한다(앞 8자만 보내면 충돌 가능성을 배제할 수 없다).
export function submitDeployApproval(
  planId: string,
  action: DeployApprovalAction,
  digest: string,
  feeConfirmed: boolean,
  guard?: { expected_mode: string; server_instance: string },
  mfaCode?: string,
): Promise<ApprovalSubmitResponse> {
  // 승인(approve)이면 `guard`(승인 직전에 다시 받은 서버 모드·인스턴스, 서버가 대조한다)를 함께 보낸다.
  // 실제 배포 모드에서는 MFA 코드도 함께 보낸다(서버는 그 세션을 만들 때 한 번 쓰고 버린다)
  return apiPost<ApprovalSubmitResponse>('/api/deploy/approval/submit', {
    plan_id: planId,
    action,
    digest,
    fee_confirmed: feeConfirmed,
    ...(guard ?? {}),
    ...(mfaCode ? { mfa_code: mfaCode } : {}),
  })
}

// /api/ops/status(api.py `ops_status`, 읽기 전용) — "04 운영" 화면이 보여주는 서버 상태·남은 기간·먼저 볼 것을 조회한다.
// mock 모드는 보여 줄 실제 값이 없어 409로 거절한다(지어내지 않는다).

export type OpsServerState = 'running' | 'stopped' | 'unknown'

export type OpsItem = {
  id: string
  kind: string
  kind_label: string
  state: string
  age_days: number
  days_left: number | null
  flags: string[]
}

// 「먼저 볼 것(주의)」 한 건 — 서버(ops_status.build_attention)가 급한 것부터 정렬해 보낸다.
export type OpsAttentionReason = {
  code: 'expired' | 'expiring_soon' | 'idle_candidate' | 'unchecked' | 'retention_unset'
  label: string
  detail: string
}

// 사유별 건수(api.py `OpsStatusOut.attention_counts`). unchecked는 자원 단위와 종류 단위 「확인하지 못함」을 모두 센다.
export type OpsAttentionCounts = Partial<Record<OpsAttentionReason['code'] | 'total', number>>

export type OpsAttention = {
  target: string
  kind: string
  kind_label: string
  whole_kind: boolean // true면 target은 종류 이름이다(그 종류를 통째로 읽지 못함)
  reasons: OpsAttentionReason[]
}

// 서버(api.py `GET /api/ops/status`)는 읽기 전용이고, 모르는 값(접속 확인·시험 기간·접속 주소)은 비워 보낸다. mock 모드는 409로 거절한다.
export type OpsStatusResponse = {
  mode: 'engine' | 'aws'
  label: string
  taken_at: string
  scope: string
  server_state: OpsServerState
  reachable: boolean
  reachable_checked: boolean
  ttl_days: number | null
  elapsed_days: number | null
  test_url: string | null
  items: OpsItem[]
  unchecked: string[]
  out_of_scope: number
  attention?: OpsAttention[] | null // 이 필드가 없는 이전 서버도 있다 — 없으면 「주의 없음」이 아니라 「확인 못 함」으로 보인다
  attention_counts?: OpsAttentionCounts | null
}

export function getOpsStatus(planId: string): Promise<OpsStatusResponse> {
  return apiGet<OpsStatusResponse>(`/api/ops/status?plan_id=${encodeURIComponent(planId)}`)
}

// 서버의 실행 모드(`SERVER_GUARD_WEB_BACKEND`) — 배포·정리 화면의 「모의 응답인지·실제 게이트인지·실제 AWS인지」 표기는
// 화면이 짐작하지 않고 이 응답의 `label`을 그대로 보여준다(api.py `/api/backend`, web_backend.MODE_LABELS).
export type BackendMode = 'mock' | 'engine' | 'aws' | 'aws-start'

export type BackendModeResponse = {
  mode: BackendMode
  label: string
  instance: string
  deploy_enabled: boolean // 배포(생성)를 받는가 — aws 모드는 복구 역할 준비 전이라 닫혀 있다
  deploy_blocked_reason: string | null
  start_role_name?: string | null // 실제 배포 모드의 시작용 역할 이름(계정 번호 없이)
  mfa_on_screen?: boolean // 승인·되돌리기 때 MFA 코드를 화면에서 받는가(aws-start)
}

export function getBackendMode(): Promise<BackendModeResponse> {
  return apiGet<BackendModeResponse>('/api/backend')
}

export type HistoryItem = {
  id: number
  at: string
  kind: string
  mode: string
  project: string
  plan_id: string
  status: string
  detail: Record<string, unknown>
}

export type HistoryResponse = { enabled: boolean; error: string; items: HistoryItem[] }

export function getHistory(limit: number): Promise<HistoryResponse> {
  return apiGet<HistoryResponse>(`/api/history?limit=${limit}`)
}

export type MeResponse = { enabled: boolean; user: { github_id: number; login: string } | null }

export function getMe(): Promise<MeResponse> {
  return apiGet<MeResponse>('/api/auth/me')
}

export function logout(): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>('/api/auth/logout', {})
}

export type TeardownResponse = {
  status: 'not_started' | 'running' | 'done' | 'left' | 'failed'
  left: string[]
  errors: string[]
  executed_at: string | null
  can_teardown: boolean
  has_app: boolean
  mode: string
  auto?: boolean // 서버가 정리 기한에 스스로 지웠다
  auto_teardown_at?: string | null // 실제 배포 모드: 이 시각까지 안 지우면 서버가 지운다
  next_retry_at?: string | null // 다 지우지 못했으면 서버가 다시 시도할 시각
  attempts?: number
  mfa_needed?: boolean // 실제 배포 모드: 배포 세션이 끝나 되돌리려면 MFA 코드가 필요하다
  // 삭제 결과(status)와 별개로, 그 결과의 기록이 아직 남았는가(#446). 옛 서버는 두 값을 보내지 않는다.
  ledger_pending?: boolean
  ledger_warning?: 'audit_pending' | 'note_pending' | 'reconcile_required' | null
}

export function startTeardown(
  planId: string,
  guard: { expected_mode: string; server_instance: string },
  mfaCode?: string,
): Promise<TeardownResponse> {
  return apiPost<TeardownResponse>('/api/deploy/teardown', { plan_id: planId, ...guard, ...(mfaCode ? { mfa_code: mfaCode } : {}) })
}

export function getTeardown(planId: string): Promise<TeardownResponse> {
  return apiGet<TeardownResponse>(`/api/deploy/teardown?plan_id=${encodeURIComponent(planId)}`)
}

export type AppCheckResponse = {
  status: 'ok' | 'starting' | 'failed' | 'check_failed' | 'no_plugin' | 'not_available' | 'no_app' | 'gone' // check_failed: 확인 명령 자체가 실패(준비 중과 다름)
  service: string | null
  http: string | null
  message: string
}

export function checkApp(planId: string, guard: { expected_mode: string; server_instance: string }): Promise<AppCheckResponse> {
  return apiPost<AppCheckResponse>('/api/deploy/app-check', { plan_id: planId, ...guard })
}
