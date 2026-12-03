// 서버 응답(`GET /api/ops/status`)을 04 운영 화면의 모양으로 옮긴다. 서버가 아는 값만 옮기고, 모르는 것은 「확인 안 함」이라고 쓴다(지어내지 않는다).
import type { OpsStatusResponse } from '../../lib/serverGuardApi'
import type { OpsOverviewData } from '../../types/ops'

const SERVER_STATE_KO: Record<OpsStatusResponse['server_state'], string> = {
  running: '실행 중',
  stopped: '모두 중지됨',
  unknown: '알 수 없음',
}

function itemStatus(state: string, flags: string[]): string {
  return flags.length ? `${state} · ${flags.join(', ')}` : state
}

export function mapOpsStatusToOverview(status: OpsStatusResponse): OpsOverviewData {
  const flagged = status.items.filter((item) => item.flags.length > 0).length
  return {
    summaryLine: `${status.label} · ${status.scope} 자원 ${status.items.length}개 · 조회 시각 ${status.taken_at}`,
    statusCards: [
      { label: '서버 상태', value: SERVER_STATE_KO[status.server_state], note: `${status.scope} 범위의 서버를 읽은 값이에요.` },
      { label: '살펴볼 자원', value: `${flagged}개`, note: '만료·방치 후보 같은 표시가 붙은 자원 수예요.' },
      {
        label: '확인하지 못한 것',
        value: status.unchecked.length ? `${status.unchecked.length}종류` : '없음',
        note: status.unchecked.length ? '확인하지 못한 종류는 「없음」이 아니에요(아래 안내).' : '조회한 종류는 모두 읽었어요.',
      },
    ],
    testAddress: { badgeLabel: '확인 안 함', url: '접속 주소와 접속 가능 여부는 이 화면이 확인하지 않아요.' },
    resources: status.items.map((item) => ({ id: item.id, name: `${item.kind_label} ${item.id}`, statusLabel: itemStatus(item.state, item.flags) })),
    resourceDetails: status.items.map((item) => ({
      id: item.id,
      name: `${item.kind_label} ${item.id}`,
      statusLabel: item.state,
      rows: [
        { label: '표시', value: item.flags.join(', ') || '없음' },
        { label: '만든 지', value: `${item.age_days}일` },
        { label: '만료까지', value: item.days_left === null ? '만료일 태그를 읽지 못했거나 없음' : `${item.days_left}일` },
      ],
    })),
    suggestion: {
      badgeLabel: '읽기 전용',
      message: '상태 조회는 자원을 바꾸지 않아요. 서버 중지·다시 시작은 아래 조치에서 확인 체크 뒤 요청하고, 삭제는 정리 화면에서 승인해요.',
      actions: [],
    },
    footnoteLines: [
      `범위(${status.scope}) 밖 자원 ${status.out_of_scope}개는 개수만 셌어요.`,
      ...status.unchecked,
      '비용은 계산하지 않아요.',
    ],
  }
}
