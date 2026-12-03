// 단계 이동 조건을 한 곳에서 정한다 — 사이드바·「다음」 버튼·App의 화면 전환이 모두 이 함수를 쓴다(#218 리뷰).
// 막히면 이유 문장을, 열려 있으면 null을 돌려준다. 시작·설계·정리는 늘 열려 있다(정리는 배포 없이도 기존 시험 자원을 다루는 입구다).
import type { StepKey } from '../components/Sidebar/Sidebar'
import type { DesignResult } from '../types/designResult'
import type { BackendMode } from './serverGuardApi'

export type DeployRecord = { planId: string; status: string }

// 배포 실행이 「계획대로 만들기 끝」인가. 게이트 허용(ALLOW)은 시작해도 된다는 판정일 뿐이고, 실제 결과는 status다
// (예: 만든 뒤 재확인에서 계획과 다르면 deviation). mock은 실제로 만들지 않으므로 승인(approved)을 끝으로 본다.
export function deployFinished(status: string, mode: BackendMode | null): boolean {
  return status === 'created' || (mode === 'mock' && status === 'approved')
}

export type StepGuardState = { design?: DesignResult; deploy?: DeployRecord; mode: BackendMode | null }

export const NEED_ANALYSIS = '시작 화면에서 프로젝트를 분석하면 그 설계서로 넘어갈 수 있어요.'

export function stepBlockedReason(step: StepKey, s: StepGuardState): string | null {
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
