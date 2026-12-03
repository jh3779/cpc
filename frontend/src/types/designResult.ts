// 설계 화면이 서버에서 받은 결과를 그대로 다음 화면에 넘긴다. 다음 화면이 다시 분석·설계하면 계획 ID와 지문이 새로 만들어져
// 사용자가 검토한 계획을 승인할 수 없다.
import type { AnalyzeResponse, PrepareResponse } from '../lib/serverGuardApi'

export type DesignResult = {
  planId: string
  digest: string
  analyzed: AnalyzeResponse
  prepared: PrepareResponse
}
