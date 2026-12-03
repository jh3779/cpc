// 서버 응답(analyzeProject + prepareDesign + opsActions.fetchOpsStatus)을 04 운영 화면이 바로 쓰는
// OpsOverviewData로 바꾼다. mapApiToDeployData.ts와 같은 원칙: 백엔드가 실제로 아는 값만 그대로 옮기고,
// 백엔드가 모르는 서술형 항목(작업 제안 문구)은 자리표시 값으로 둔다.
import { KIND_KO } from '../Design/mapApiToDesignDocument'
import type { AnalyzeResponse, OpsStatusResponse, PrepareResponse, ResourceSpecOut } from '../../lib/serverGuardApi'
import type { OpsOverviewData, OpsResourceDetail, OpsResourceSummary } from '../../types/ops'

const SERVER_STATE_KO: Record<OpsStatusResponse['server_state'], string> = {
  running: '실행 중',
  stopped: '중지됨',
  unknown: '확인 전',
}

function resourceId(spec: ResourceSpecOut, index: number): string {
  return spec.name ?? `${spec.kind}-${index}`
}

function resourceDetailRows(spec: ResourceSpecOut): OpsResourceDetail['rows'] {
  const params = Object.entries(spec.params)
    .map(([key, value]) => `${key}=${String(value)}`)
    .join(' · ')
  return [
    { label: '서비스 / 앱', value: `${KIND_KO[spec.kind] ?? spec.kind}${spec.name ? ` / ${spec.name}` : ''}` },
    { label: '설정', value: params || '(인자 없음)' },
  ]
}

export function mapApiToOpsOverview(
  analyzed: AnalyzeResponse,
  prepared: PrepareResponse,
  opsStatus: OpsStatusResponse,
): OpsOverviewData {
  const specs = prepared.specs ?? []
  const remainingDays = Math.max(opsStatus.ttl_days - opsStatus.elapsed_days, 0)

  const resources: OpsResourceSummary[] = specs.map((spec, index) => ({
    id: resourceId(spec, index),
    name: KIND_KO[spec.kind] ?? spec.kind,
    statusLabel: spec.name ?? '생성 예정',
  }))

  const resourceDetails: OpsResourceDetail[] = specs.map((spec, index) => ({
    id: resourceId(spec, index),
    name: KIND_KO[spec.kind] ?? spec.kind,
    statusLabel: '선택됨',
    rows: resourceDetailRows(spec),
  }))

  return {
    summaryLine: `${analyzed.profile.project} 팀 테스트 · 총 ${opsStatus.ttl_days}일 중 ${opsStatus.elapsed_days}일이 지난 데모`,
    statusCards: [
      {
        label: '앱 접속 확인',
        value: opsStatus.reachable ? '접속 확인됨' : '접속 확인 안 됨',
        note: '실제 접속 테스트 결과예요.',
      },
      {
        label: '서버 상태',
        value: SERVER_STATE_KO[opsStatus.server_state],
        note: '실제 EC2 상태를 조회한 값이에요.',
      },
      {
        label: '종료까지',
        value: `${remainingDays}일`,
        note: `총 ${opsStatus.ttl_days}일 테스트 일정이에요.`,
      },
    ],
    testAddress: {
      badgeLabel: opsStatus.test_url ? '실제 접속 주소' : '예시 주소 · 실제 앱 아님',
      url: opsStatus.test_url ?? 'https://team-test.example/app',
    },
    resources,
    resourceDetails,
    suggestion: {
      badgeLabel: '작업 제안 · 디자인만',
      message: '테스트가 끝났나요? 더 필요하면 기간을 늘리고, 끝났다면 백업과 정리를 검토하세요.',
      actions: [{ label: '기간 늘리기' }, { label: '백업 검토' }, { label: '정리 검토' }],
    },
    footnoteLines: [
      '희망 예산 $10은 목표 금액이며 요금 산정값이 아니에요. 실제 사용 요금은 이 화면에 없어요.',
      '위 작업 제안은 연결되지 않았으며, 실제 AWS 작업을 수행하지 않아요.',
    ],
  }
}
