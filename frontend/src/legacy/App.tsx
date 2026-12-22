import { useState } from 'react'
import { StepGuardContext } from './context/stepGuardContext'
import { stepBlockedReason } from '../lib/stepGuard'
import type { DeployRecord } from '../lib/stepGuard'
import { useBackendMode } from '../hooks/useBackendMode'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPageContainer from './pages/Design/DesignPageContainer'
import DeployPageContainer from './pages/Deploy/DeployPageContainer'
import OpsPageContainer from './pages/Ops/OpsPageContainer'
import CleanupPage from './pages/Cleanup/CleanupPage'
import type { StepKey } from './components/Sidebar/Sidebar'
import { useCurrentWork } from '../hooks/useCurrentWork'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy', 'ops', 'cleanup']

function App() {
  const [page, setPage] = useState<StepKey>('start')
  // 지금 다루는 프로젝트 하나(분석 → 설계 계획). 배포 화면은 이 계획을 그대로 승인하고, 운영·정리 화면도 같은 plan_id로 조회한다.
  // 아직 없으면(분석 없이 넘어온 경우) undefined로 두고, 각 화면이 자기 mock 값을 쓴다.
  const { work, design, setAnalysis, analyzePath, setAppSource } = useCurrentWork()
  const planId = design?.planId
  const { mode } = useBackendMode()
  // 마지막 배포 실행 결과(계획 ID·상태). 운영 단계는 이 계획이 「만들기 완료」일 때만 열린다(lib/stepGuard).
  const [deploy, setDeploy] = useState<DeployRecord | undefined>(undefined)
  const guard = (step: StepKey) => stepBlockedReason(step, { design, deploy, mode })

  // 사이드바·「다음」 버튼 어느 쪽에서 오든 같은 조건으로 막는다(화면이 막혀 있어도 여기서 한 번 더).
  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step) && guard(step) === null) setPage(step)
  }

  let screen
  if (page === 'design') {
    // 분석이 바뀌면 설계 화면을 새로 그린다 — 앞 프로젝트의 앱 저장소 주소가 입력칸에 남아 새 프로젝트에 붙지 않게(#227 리뷰)
    screen = (
      <DesignPageContainer
        key={work.analysis ? `${work.analysis.profile.project}:${work.analysis.design_text.length}:${work.analysis.source_commit ?? ''}` : 'none'}
        work={work}
        onAnalyzePath={analyzePath}
        onAppSource={setAppSource}
        onNavigate={handleNavigate}
      />
    )
  } else if (page === 'deploy') {
    // 계획이 바뀌면 배포 화면을 새로 그린다 — 처음 열 때 받은 계획을 계속 승인하지 않게. 새 계획을 준비하는 동안은 승인을 막는다(#216 리뷰).
    screen = (
      <DeployPageContainer
        key={design?.planId ?? 'none'}
        design={design}
        preparing={work.status === 'loading'}
        onNavigate={handleNavigate}
        onDeployResult={setDeploy}
        deployResult={deploy}
      />
    )
  } else if (page === 'ops') {
    screen = <OpsPageContainer planId={planId} onNavigate={handleNavigate} />
  } else if (page === 'cleanup') {
    screen = <CleanupPage planId={planId} onNavigate={handleNavigate} />
  } else {
    screen = <ProjectStartPage onNavigate={handleNavigate} onAnalysisChange={setAnalysis} current={work.analysis} />
  }
  return <StepGuardContext.Provider value={guard}>{screen}</StepGuardContext.Provider>
}

export default App
