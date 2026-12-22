// 단계 이동 조건을 한 곳에서 정한다 — 사이드바·「다음」 버튼·App의 화면 전환이 모두 이 함수를 쓴다(#218 리뷰).
// 막히면 이유 문장을, 열려 있으면 null을 돌려준다. 시작·설계는 늘 열려 있고, 정리는 실제 배포 모드(aws-start)만 빼고 열려 있다
// (정리는 배포 없이도 기존 시험 자원을 다루는 입구다).
import type { StepKey } from '../legacy/components/Sidebar/Sidebar'
import type { DesignResult } from '../types/designResult'
import type { BackendMode } from './serverGuardApi'
import type { GateVerdict } from '../types/deploy'

// 이 계획의 승인 실행 결과. 단계 가드는 planId·status만 보고, 배포 화면은 다시 열 때 나머지로 결과를 복원한다(#238 리뷰 — 화면을 떠났다 오면 「승인 대기」로 돌아가던 것).
export type DeployRecord = { planId: string; status: string; verdict?: GateVerdict | null; created?: string[]; error?: string | null }

// 배포 실행이 「계획대로 만들기 끝」인가. 게이트 허용(ALLOW)은 시작해도 된다는 판정일 뿐이고, 실제 결과는 status다
// (예: 만든 뒤 재확인에서 계획과 다르면 deviation). mock은 실제로 만들지 않으므로 승인(approved)을 끝으로 본다.
export function deployFinished(status: string, mode: BackendMode | null): boolean {
  return status === 'created' || (mode === 'mock' && status === 'approved')
}

export type StepGuardState = { design?: DesignResult; deploy?: DeployRecord; mode: BackendMode | null }

export const NEED_ANALYSIS = '시작 화면에서 프로젝트를 분석하면 그 설계서로 넘어갈 수 있어요.'

// 실제 배포 모드(aws-start) 서버는 정리 화면을 쓰지 않는다(배포 화면의 「이번 배포 되돌리기」만 한다) — 막다른 화면으로 보내지 않는다.
export const CLEANUP_OFF_IN_AWS_START = '실제 배포 모드에서는 정리 화면을 쓰지 않아요 — 배포 화면에서 되돌려 주세요.'

export function stepBlockedReason(step: StepKey, s: StepGuardState): string | null {
  if (step === 'cleanup') return s.mode === 'aws-start' ? CLEANUP_OFF_IN_AWS_START : null
  if (step !== 'deploy' && step !== 'ops') return null
  if (!s.design) return NEED_ANALYSIS
  if (s.design.prepared.gate_verdict !== 'ALLOW') {
    return `게이트가 통과시키지 않았어요(${s.design.prepared.gate_code ?? '사유 없음'}) — 설계 화면의 게이트 판정을 확인해 주세요.`
  }
  if (step === 'ops') {
    const d = s.deploy
    if (!d || d.planId !== s.design.planId || !deployFinished(d.status, s.mode)) {
      return '배포가 계획대로 끝나야 운영 화면을 볼 수 있어요(배포 화면에서 승인한 뒤 결과가 「만들기 완료」일 때).'
    }
  }
  return null
}
