// "02 설계" 화면(설계서 + IAM 역할 결정)이 그리는 데이터 모양.
// 지금은 mock 데이터로만 채워지지만, 실제 서버(designer.py가 만드는 계획·gate.py의 판정)와
// 연결될 때 이 타입에 맞춰 응답을 매핑하면 됨. 백엔드 내부 필드명을 그대로 베끼지 않고
// 화면이 바로 쓸 수 있는 모양으로 둔다.

export type TocStatus = 'done' | 'pending'

export type TocItem = {
  id: string
  label: string
  status: TocStatus
}

export type SummaryCard = {
  label: string
  value: string
}

export type AnalysisRow = {
  item: string
  judgment: string
  basis: string
}

export type ResourceRow = {
  name: string
  spec: string
  reason: string
  /** true면 IAM 역할이 이 값만 허용해서 바꿀 수 없음(자물쇠), false면 바꿀 수 있음(체크) */
  locked: boolean
}

export type OperationInfo = {
  /** null이면 아직 책임자가 정해지지 않음 → "미정" 배지로 표시 */
  owner: string | null
  purpose: string
  usagePeriod: string
  estimatedCost: string
}

export type GateVerdict = 'allow' | 'hold' | 'deny'

// 설계를 준비하며 서버가 만든 시작용 IAM 템플릿(실행 권한) — 내려받아 AWS 콘솔에서 스택 하나로 만든다.
// 예시 설계서이거나 서버가 템플릿을 못 만들었으면 null이고, 화면은 그 이유를 보여 준다.
export type StartTemplateInfo = {
  filename: string
  sha256: string
  downloadUrl: string
  consoleUrl: string
  stackName: string
  testerConsoleUrl: string
}

export type DesignDocumentData = {
  planId: string
  project: string
  title: string
  reviewStatusLabel: string
  authoredBy: string
  draftVersion: string
  createdAtLabel: string
  summary: {
    description: string
    cards: SummaryCard[]
  }
  analysis: {
    description: string
    rows: AnalysisRow[]
  }
  resources: {
    rows: ResourceRow[]
  }
  security: {
    notes: string[]
  }
  operations: OperationInfo
  toc: TocItem[]
  gate: {
    verdict: GateVerdict
    message: string
  }
  todo: {
    remainingCount: number
    message: string
  }
  startTemplate: StartTemplateInfo | null
  startTemplateError?: string | null
}
