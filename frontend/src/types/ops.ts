// "04 운영" 화면(팀 테스트 중 앱 상태 확인)이 그리는 데이터 모양.
// 배포 전 승인 화면과 달리 운영 화면은 사용자가 직접 트리거하는 동작이 없는 조회 전용 시안이라
// Design/Deploy 화면과 같은 방식으로 `data` prop 기본값(mock)만 받는다. 실제 백엔드가 생기면
// OpsPageContainer가 lib/serverGuardApi.ts 호출 결과를 매핑해 내려주면 된다.

export type OpsStatusCard = {
  label: string
  value: string
  note: string
}

export type OpsResourceSummary = {
  id: string
  name: string
  statusLabel: string
}

export type OpsResourceDetailRow = {
  label: string
  value: string
}

export type OpsResourceDetail = {
  id: string
  name: string
  statusLabel: string
  rows: OpsResourceDetailRow[]
}

export type OpsAttentionReasonLine = {
  label: string
  detail: string
}

export type OpsAttentionItem = {
  id: string
  kind: string // 종류가 다르면 같은 ID가 있을 수 있어(port.py AmbiguousResource) 자원은 (kind, id)로 찾는다
  wholeKind: boolean // true면 id는 종류 이름이다(그 종류를 통째로 읽지 못함) — 자원 ID와 섞어 찾지 않는다
  name: string
  reasons: OpsAttentionReasonLine[]
}

// 「먼저 볼 것(주의)」 — received가 false면 서버가 목록을 보내지 않은 것이라 「주의 없음」으로 그리지 않는다.
export type OpsAttentionSummary = {
  received: boolean
  countLabel: string
  note: string
  entries: OpsAttentionItem[]
}

export type OpsSuggestionAction = {
  label: string
}

export type OpsOverviewData = {
  summaryLine: string
  statusCards: OpsStatusCard[]
  testAddress: {
    badgeLabel: string
    url: string
  }
  attention: OpsAttentionSummary
  resources: OpsResourceSummary[]
  resourceDetails: OpsResourceDetail[]
  suggestion: {
    badgeLabel: string
    message: string
    actions: OpsSuggestionAction[]
  }
  footnoteLines: string[]
}
