// "03 배포" 화면(배포 전 확인 → AWS 연결 → 승인과 생성)이 그리는 데이터 모양.
// code/server_guard의 api.py(FastAPI)에는 아직 AWS 연결·승인 제출에 맞는 엔드포인트가 없다(모의 실행은
// API로 꺼내지 않았다 — api.py docstring). 그래서 배포 전 확인·승인 요청서는 Design 화면과 같은 방식으로
// `data` prop 기본값(mock)으로 받고, 실제 백엔드가 생기면 DesignPageContainer처럼 DeployPageContainer가
// lib/serverGuardApi.ts 호출 결과를 매핑해 내려주면 된다. AWS 연결·승인 제출만 사람이 트리거하는 비동기
// 동작이라 `legacy/pages/Deploy/deployActions.ts`를 거친다(지금은 그 파일 안에서만 모의 처리).

import type { GateVerdict } from './designDocument'

export type { GateVerdict } from './designDocument'

export type DeploySubStep = 'overview' | 'aws' | 'approval'

export type AwsConnectionStatus = 'idle' | 'connecting' | 'connected' | 'error'

export type ApprovalSubmitStatus = 'idle' | 'submitting' | 'submitted' | 'held' | 'error'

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
  /** 설계서 지문(digest) 전체. 승인 제출 때 그대로 서버에 보내 "이 계획 내용 그대로"임을 증명한다
   * (서버가 다른 내용으로 바뀐 계획을 승인된 것으로 착각하지 않게). 화면에는 `confirmationCode`(앞 8자)만
   * 보여준다. */
  digest: string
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
   * 화면에서 실시간으로 바뀌는 상태라 DeployPage가 따로 계산한다. */
  preChecks: ApprovalPreCheckItem[]
  gate: {
    verdict: GateVerdict
    message: string
  }
  /** 승인 대상(이어받은 지문)과 이 화면이 지금 보여주는 자원·게이트 판정(방금 다시 분석한 지문)이
   * 다르면 true — 보이는 계획과 승인하는 계획이 다를 수 있다는 뜻이라 승인을 막아야 한다. */
  digestMismatch: boolean
}
