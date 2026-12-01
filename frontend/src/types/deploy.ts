// "03 배포" 화면(배포 전 확인 → AWS 연결 → 승인과 생성)이 그리는 데이터 모양과 비동기 상태.
// AWS 연결 확인·승인 제출은 사람이 트리거하고 서버 쪽 판단이 필요한 동작이라 `api/deploy.ts`를 거쳐
// 비동기로 처리한다. 지금은 code/server_guard에 이 화면용 JSON API가 없어(webapp.py는 로컬 전용
// HTML 화면만 돌림) `pages/Deploy/deploy.mock.ts` 응답을 흉내 내지만, 실제 연동 시
// deployer.py(PrepareResult·Deployment)·gate.py(Approval·Decision)가 돌려주는 값을
// 이 타입에 맞춰 매핑하면 됨. 백엔드 내부 필드명을 그대로 베끼지 않고 화면이 바로 쓸 수 있는 모양으로 둔다.

import type { GateVerdict } from './designDocument'

export type { GateVerdict } from './designDocument'

export type AsyncStatus = 'idle' | 'loading' | 'success' | 'error'

export type DeploySubStep = 'overview' | 'aws' | 'approval'

// --- 배포 전 확인(overview) ---

export type DeployResourceCard = {
  name: string
  type: string
  description: string
}

export type DeployChecklistItem = {
  id: string
  label: string
  description: string
}

export type DeployOverviewData = {
  project: string
  summaryLine: string
  resources: DeployResourceCard[]
  checklist: DeployChecklistItem[]
}

// --- AWS 연결 ---

export type AwsConnectionResult = {
  connected: true
  roleArn: string
}

// --- 승인과 생성 ---

export type ApprovalResourceRow = {
  name: string
  sub: string
  spec: string
  statusLabel: string
}

export type ApprovalFeeCard = {
  label: string
  value: string
}

export type ApprovalConditionRow = {
  label: string
  value: string
}

export type ApprovalPreCheckItem = {
  label: string
  value: string
}

export type ApprovalRequestData = {
  planId: string
  statusLabel: string
  title: string
  basisLabel: string
  confirmationCode: string
  expiresAtLabel: string
  resourceRows: ApprovalResourceRow[]
  fee: {
    cards: ApprovalFeeCard[]
    note: string
  }
  conditions: ApprovalConditionRow[]
  /** 설계서 확정 · IAM 역할 연결처럼 승인 이전에 이미 끝난 확인만 담는다. 예상 요금 확인·사용자 승인은
   * 화면에서 실시간으로 바뀌는 상태라 훅이 따로 계산한다. */
  preChecks: ApprovalPreCheckItem[]
  gate: {
    verdict: GateVerdict
    message: string
  }
}

export type ApprovalSubmitResult = {
  verdict: GateVerdict
}
