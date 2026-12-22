// 서버 응답(analyzeProject + prepareDesign)을 03 배포 화면이 바로 쓰는 DeployOverviewData·
// ApprovalRequestData로 바꾼다. mapApiToDesignDocument.ts와 같은 원칙: 백엔드가 실제로 아는 값만
// 그대로 옮기고, 백엔드가 모르는 서술형 항목(예상 요금 금액, 조건 문구)은 자리표시 값으로 둔다.
import { formatParam } from '../../../lib/formatParam'
import { KIND_KO } from '../Design/mapApiToDesignDocument'
import type { AnalyzeResponse, PrepareResponse, ResourceSpecOut } from '../../../lib/serverGuardApi'
import type { ApprovalRequestData, DeployOverviewData, GateVerdict } from '../../../types/deploy'

const VERDICT_MAP: Record<string, GateVerdict> = { ALLOW: 'allow', HOLD: 'hold', DENY: 'deny' }

function gateMessage(res: PrepareResponse): string {
  if (!res.ok) return `설계서가 거부됐어요 · ${res.code}`
  if (res.gate_verdict === 'ALLOW') return '허용 범위 안이에요 · 통과'
  if (res.gate_verdict === 'HOLD') return `보류 · ${res.gate_code ?? ''}`
  return `거부됨 · ${res.gate_code ?? ''} ${(res.gate_reasons ?? []).join(', ')}`.trim()
}

function resourceRow(spec: ResourceSpecOut): ApprovalRequestData['resourceRows'][number] {
  const params = Object.entries(spec.params)
    .map(([key, value]) => formatParam(key, value))
    .join(' · ')
  return {
    name: KIND_KO[spec.kind] ?? spec.kind,
    sub: spec.name ?? '생성 후 정해져요',
    spec: params || '(인자 없음)',
    statusLabel: '만들 예정',
  }
}

export function mapApiToDeployOverview(analyzed: AnalyzeResponse, prepared: PrepareResponse): DeployOverviewData {
  const { profile } = analyzed
  return {
    project: profile.project,
    summaryLine: `${profile.project} · 종류 ${profile.kind} · 자원 ${prepared.specs?.length ?? 0}개`,
    resources: (prepared.specs ?? []).map((spec) => ({
      name: KIND_KO[spec.kind] ?? spec.kind,
      type: spec.kind,
      description: spec.name ? `이름: ${spec.name}` : '설계서에서 만든 자원',
    })),
    checklist: [
      { id: 'account', label: '01 계정·권한', description: 'AWS 연결에서 확인해요.' },
      { id: 'access', label: '02 접속 범위', description: '설계서의 access 값을 따라요.' },
      { id: 'fee', label: '03 예상 요금', description: '실제 예상 요금은 미산정이에요.' },
    ],
  }
}

// inherited가 있으면(설계 화면에서 이어받은 plan_id·지문) 승인 대상을 그 값으로 못박는다 —
// 이 컨테이너가 화면에 보여줄 자원·게이트 판정을 얻으려고 다시 분석·설계를 돌리더라도, 실제로
// "승인"하는 대상은 사용자가 설계 화면에서 검토한 그 계획이어야 한다(다른 계획이 아님).
export function mapApiToApprovalRequest(
  prepared: PrepareResponse,
  inherited?: { planId: string; digest: string },
): ApprovalRequestData {
  const verdict: GateVerdict = (prepared.gate_verdict && VERDICT_MAP[prepared.gate_verdict]) || 'hold'
  const planId = inherited?.planId ?? prepared.plan_id ?? '(아직 없음 · 게이트가 거부함)'
  const digest = inherited?.digest ?? prepared.digest ?? ''
  // 이어받은 지문과 이 화면이 방금 다시 분석해 얻은 지문이 다르면, 지금 보여주는 자원·게이트 판정은
  // 승인 대상(이어받은 계획)의 것이 아니다 — 보이는 것과 승인하는 것이 어긋나므로 승인을 막아야 한다.
  const digestMismatch = Boolean(inherited && prepared.digest !== inherited.digest)
  return {
    planId,
    digest,
    statusLabel: '승인 대기',
    title: '생성 승인 요청서',
    basisLabel: '서버가 방금 만든 설계서',
    confirmationCode: digest.slice(0, 8) || '—',
    expiresAtLabel: '서버 응답 기준 · 응답이 없으면 아무것도 만들지 않아요',
    resourceRows: (prepared.specs ?? []).map(resourceRow),
    fee: {
      cards: [
        { label: '켜 두는 동안 하루', value: '[미산정]' },
        { label: '전체 기간 합계', value: '[미산정]' },
        { label: '희망 예산', value: '[확인 필요]' },
      ],
      note: '예상 요금은 서버가 아직 계산해 주지 않아요.',
    },
    conditions: [
      { label: '접속', value: '외부에서 들어오는 연결 없음 · SSM으로만' },
      { label: '실행 권한', value: '연결된 IAM 역할 · 이 역할이 허용하는 일만 해요' },
    ],
    preChecks: [
      { label: '설계서 확정', value: prepared.ok ? '✓' : '✗' },
      { label: 'IAM 역할 연결', value: 'AWS 연결에서' },
    ],
    gate: { verdict, message: gateMessage(prepared) },
    digestMismatch,
  }
}
