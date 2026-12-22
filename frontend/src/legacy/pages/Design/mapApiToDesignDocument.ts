// 서버 응답(analyzeProject + prepareDesign)을 화면이 바로 쓰는 DesignDocumentData로 바꾼다.
// 백엔드가 실제로 알아낸 값(분석 근거·계획·게이트 판정)만 그대로 옮기고, 백엔드가 모르는 서술형 항목
// (요약 설명 문장, 보안 설명, IAM 선택지, 책임자 등)은 자리표시 값으로 둔다 — 지어내지 않는다.
import { apiUrl } from '../../../lib/apiClient'
import { formatParam } from '../../../lib/formatParam'
import type { AnalyzeResponse, PrepareResponse, ResourceSpecOut } from '../../../lib/serverGuardApi'
import type { DesignDocumentData, GateVerdict, ResourceRow } from '../../../types/designDocument'

export const KIND_KO: Record<string, string> = {
  instance: 'EC2',
  db_instance: 'RDS',
  log_group: 'CloudWatch Logs',
  security_group: 'Security Group',
  role: 'IAM 역할',
  instance_profile: '인스턴스 프로필',
  function: 'Lambda',
  volume: '볼륨',
}

// 접속·권한용 자원은 설계서가 아니라 코드가 덧붙인 것이라 바꿀 수 없다(designer.py 주석과 같다).
const LOCKED_KINDS = new Set(['security_group', 'role', 'instance_profile'])

const VERDICT_MAP: Record<string, GateVerdict> = { ALLOW: 'allow', HOLD: 'hold', DENY: 'deny' }

function specRow(spec: ResourceSpecOut): ResourceRow {
  const params = Object.entries(spec.params)
    .map(([key, value]) => formatParam(key, value))
    .join(' · ')
  return {
    name: KIND_KO[spec.kind] ?? spec.kind,
    spec: params || '(인자 없음)',
    reason: spec.name ? `이름: ${spec.name}` : '설계서에서 만든 자원',
    locked: LOCKED_KINDS.has(spec.kind),
  }
}

function gateMessage(res: PrepareResponse): string {
  if (!res.ok) return `설계서가 거부됐어요 · ${res.code}`
  if (res.gate_verdict === 'ALLOW') return '허용 범위 안이에요 · 통과'
  if (res.gate_verdict === 'HOLD') return `보류 · ${res.gate_code ?? ''}`
  return `거부됨 · ${res.gate_code ?? ''} ${(res.gate_reasons ?? []).join(', ')}`.trim()
}

export function mapApiToDesignDocument(
  analyzed: AnalyzeResponse,
  prepared: PrepareResponse,
  purpose: string,
  usagePeriod: string = '설계서의 ttl_days를 따라요', // 실제 배포 모드는 설계서 기한을 쓰지 않아 호출하는 쪽이 바꿔 준다
): DesignDocumentData {
  const { profile } = analyzed
  const rows: ResourceRow[] = (prepared.specs ?? []).map(specRow)
  const verdict: GateVerdict = (prepared.gate_verdict && VERDICT_MAP[prepared.gate_verdict]) || 'hold'

  return {
    planId: prepared.plan_id ?? '(아직 없음 · 게이트가 거부함)',
    project: profile.project,
    title: `${profile.project} 설계서`,
    reviewStatusLabel: '검토 중',
    authoredBy: 'CPC 자동 작성 · 규칙 기반',
    draftVersion: 'v1',
    createdAtLabel: new Date().toISOString().slice(0, 10),
    summary: {
      description: `분석 결과(종류: ${profile.kind}, 포트: ${profile.port})를 바탕으로 규칙이 만든 설계서예요. 실제 생성은 아직 하지 않았어요.`,
      cards: [
        { label: '종류', value: profile.kind },
        { label: '런타임', value: profile.framework !== 'unknown' ? profile.framework : profile.runtime },
        { label: 'DB', value: profile.needs.db_engine },
      ],
    },
    analysis: {
      description: '프로젝트 파일을 정해진 규칙으로 읽은 결과예요. .env 같은 비밀 파일은 열지 않았어요.',
      rows: profile.evidence.map((ev) => ({ item: ev.field, judgment: ev.value, basis: `${ev.path} · ${ev.source}` })),
    },
    resources: { rows },
    security: {
      notes: [
        '외부에서 들어오는 연결은 열지 않아요 (Security Group inbound 없음).',
        '팀원은 SSM Session Manager로만 서버에 접속해요.',
        '전체 권한(AdministratorAccess)은 쓰지 않아요.',
      ],
    },
    operations: {
      owner: null,
      purpose,
      usagePeriod,
      estimatedCost: '배포 단계에서 확인',
    },
    toc: [
      { id: 'summary', label: '1. 요약', status: 'done' },
      { id: 'analysis', label: '2. 분석 근거', status: 'done' },
      { id: 'resources', label: '3. 구성', status: prepared.ok ? 'done' : 'pending' },
      { id: 'security', label: '4. 보안 · 접속', status: 'done' },
      { id: 'operations', label: '5. 운영 정보', status: 'pending' },
      { id: 'iam', label: '다음 · IAM 역할', status: 'pending' },
    ],
    gate: { verdict, message: gateMessage(prepared) },
    todo: { remainingCount: 1, message: '책임자가 아직 미정이에요. 설계서 편집은 준비 중이라 지금은 바꿀 수 없어요(배포 준비는 할 수 있어요).' },
    // 서버가 설계를 준비하며 만든 템플릿(없으면 null + 사유 종류) — 응답 필드를 그대로 옮긴다
    startTemplate: prepared.start_template
      ? {
          filename: prepared.start_template.filename,
          sha256: prepared.start_template.sha256,
          downloadUrl: apiUrl(prepared.start_template.download_path),
          consoleUrl: prepared.start_template.console_url,
          stackName: prepared.start_template.stack_name,
          testerConsoleUrl: prepared.start_template.tester_console_url,
        }
      : null,
    startTemplateError: prepared.start_template_error ?? null,
  }
}
