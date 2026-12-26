// 서버 응답(`GET /api/ops/status`)을 04 운영 화면의 모양으로 옮긴다. 서버가 아는 값만 옮기고, 모르는 것은 「확인 안 함」이라고 쓴다(지어내지 않는다).
import type { OpsAttention, OpsStatusResponse } from '../../../lib/serverGuardApi'
import type { OpsAttentionItem, OpsAttentionSummary, OpsOverviewData, OpsStatusCard } from '../../../types/ops'

const SERVER_STATE_KO: Record<OpsStatusResponse['server_state'], string> = {
  running: '실행 중',
  stopped: '모두 중지됨',
  unknown: '알 수 없음',
}

function itemStatus(state: string, flags: string[]): string {
  return flags.length ? `${state} · ${flags.join(', ')}` : state
}

const ATTENTION_UNCHECKED = '확인 못 함'
const UNCHECKED_CARD_LABEL = '확인하지 못한 것'

// 종류가 다르면 같은 ID가 있을 수 있어(port.py AmbiguousResource) 화면 안의 자원 구분은 종류와 ID를 함께 쓴다.
function resourceKey(kind: string, id: string): string {
  return `${kind}/${id}`
}

function attentionItem(entry: OpsAttention): OpsAttentionItem {
  return {
    id: entry.target,
    kind: entry.kind,
    wholeKind: entry.whole_kind,
    name: entry.whole_kind ? `${entry.kind_label} 전체` : `${entry.kind_label} ${entry.target}`,
    reasons: entry.reasons.map((reason) => ({ label: reason.label, detail: reason.detail })),
  }
}

// 이전 서버는 attention을 보내지 않는다 — 빈 목록과 달리 「주의 없음」이 아니므로 「확인 못 함」으로 둔다.
function mapAttention(attention: OpsStatusResponse['attention']): OpsAttentionSummary {
  if (!Array.isArray(attention)) {
    return {
      received: false,
      countLabel: ATTENTION_UNCHECKED,
      note: '서버가 주의 목록을 보내지 않았어요(이전 버전 서버). 「주의 없음」이 아니에요.',
      entries: [],
    }
  }
  return {
    received: true,
    countLabel: `${attention.length}건`,
    note: attention.length ? '급한 것부터 보여요(순서는 서버가 정해요).' : '조회한 범위에서 먼저 볼 것이 없어요.',
    entries: attention.map(attentionItem),
  }
}

function attentionRow(attention: OpsAttentionSummary, kind: string, id: string): string {
  if (!attention.received) return ATTENTION_UNCHECKED
  const entry = attention.entries.find((candidate) => !candidate.wholeKind && candidate.kind === kind && candidate.id === id)
  return entry ? entry.reasons.map((reason) => `${reason.label} — ${reason.detail}`).join(' / ') : '없음'
}

// 「없음」은 자원 단위·종류 단위 모두 확인하지 못한 것이 없을 때만 쓴다. 건수가 없으면(이전 서버) 「확인 못 함」이다.
function uncheckedCard(status: OpsStatusResponse): OpsStatusCard {
  const unchecked = status.attention_counts?.unchecked
  const failedLookups = status.unchecked.length
  if (typeof unchecked !== 'number') {
    return { label: UNCHECKED_CARD_LABEL, value: ATTENTION_UNCHECKED, note: '서버가 건수를 보내지 않았어요(이전 버전 서버). 「없음」이 아니에요.' }
  }
  if (unchecked > 0) {
    return { label: UNCHECKED_CARD_LABEL, value: `${unchecked}건`, note: '자원 단위(활동 신호 없음 등)와 종류 단위 조회 실패를 모두 셌어요. 「없음」이 아니에요.' }
  }
  if (failedLookups > 0) {
    // 판정할 자원이 없어 주의 목록에는 없지만 조회 실패는 있었다(예: 방치 판정 조회) — 아래 안내와 어긋나지 않게 「없음」으로 쓰지 않는다.
    return { label: UNCHECKED_CARD_LABEL, value: `조회 실패 ${failedLookups}건`, note: '확인하지 못한 조회는 「없음」이 아니에요(아래 안내).' }
  }
  return { label: UNCHECKED_CARD_LABEL, value: '없음', note: '조회한 자원과 종류는 모두 읽었어요.' }
}

// 실제 배포 모드(aws-start)의 문구 — 들어오는 연결이 없고 정리 화면을 쓰지 않으며, 만료는 설계서 기한이 아니라 만든 뒤 50분 삭제 시도(CPC가 켜져 있을 때)다.
// 호출하는 쪽(OpsPageContainer)이 lib/awsStartScope의 값을 넘긴다. 이 파일은 타입 import만 둔다(Node로 직접 실행하는 시험 — test_ops_attention_frontend.py).
export type OpsAwsStartCopy = { addressBadge: string; addressText: string; deleteNote: string; expiry: string; expiryLabel: string }

export function mapOpsStatusToOverview(status: OpsStatusResponse, awsStart?: OpsAwsStartCopy | null): OpsOverviewData {
  const attention = mapAttention(status.attention)
  return {
    summaryLine: `${status.label} · ${status.scope} 자원 ${status.items.length}개 · 조회 시각 ${status.taken_at}`,
    statusCards: [
      { label: '서버 상태', value: SERVER_STATE_KO[status.server_state], note: `${status.scope} 범위의 서버를 읽은 값이에요.` },
      { label: '먼저 볼 것', value: attention.countLabel, note: attention.note },
      uncheckedCard(status),
    ],
    testAddress: awsStart
      ? { badgeLabel: awsStart.addressBadge, url: awsStart.addressText }
      : { badgeLabel: '확인 안 함', url: '접속 주소와 접속 가능 여부는 이 화면이 확인하지 않아요.' },
    attention,
    resources: status.items.map((item) => ({
      id: resourceKey(item.kind, item.id),
      name: `${item.kind_label} ${item.id}`,
      statusLabel: itemStatus(item.state, item.flags),
    })),
    resourceDetails: status.items.map((item) => ({
      id: resourceKey(item.kind, item.id),
      name: `${item.kind_label} ${item.id}`,
      statusLabel: item.state,
      rows: [
        { label: '먼저 볼 것', value: attentionRow(attention, item.kind, item.id) },
        { label: '표시', value: item.flags.join(', ') || '없음' },
        ...(item.kind === 'db_instance' && typeof item.allocated_storage_gb === 'number'
          ? [{ label: '할당 저장 용량', value: `${item.allocated_storage_gb} GB · 실제 사용량 아님` }]
          : []),
        { label: '만든 지', value: `${item.age_days}일` },
        // 실제 배포 모드: 남은 시간이 아니라 규칙이다(정확한 시각은 배포 화면의 되돌리기 카드) — 레이블도 「만료까지」가 아니게(#251 리뷰)
        awsStart
          ? { label: awsStart.expiryLabel, value: awsStart.expiry }
          : { label: '만료까지', value: item.days_left === null ? '만료일 태그를 읽지 못했거나 없음' : `${item.days_left}일` },
      ],
    })),
    suggestion: {
      badgeLabel: '읽기 전용',
      message: awsStart
        ? `상태 조회는 자원을 바꾸지 않아요. ${awsStart.deleteNote}`
        : '상태 조회는 자원을 바꾸지 않아요. 서버 중지·다시 시작은 아래 조치에서 확인 체크 뒤 요청하고, 삭제는 정리 화면에서 승인해요.',
      actions: [],
    },
    footnoteLines: [
      `범위(${status.scope}) 밖 자원 ${status.out_of_scope}개는 개수만 셌어요.`,
      ...status.unchecked,
      '비용은 계산하지 않아요.',
    ],
  }
}
