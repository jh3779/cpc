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
  resources: OpsResourceSummary[]
  resourceDetails: OpsResourceDetail[]
  suggestion: {
    badgeLabel: string
    message: string
    actions: OpsSuggestionAction[]
  }
  footnoteLines: string[]
}
