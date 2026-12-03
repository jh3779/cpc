import { useState } from 'react'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPageContainer from './pages/Design/DesignPageContainer'
import DeployPageContainer from './pages/Deploy/DeployPageContainer'
import OpsPageContainer from './pages/Ops/OpsPageContainer'
import CleanupPage from './pages/Cleanup/CleanupPage'
import type { StepKey } from './components/Sidebar/Sidebar'
import type { DesignResult } from './types/designResult'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy', 'ops', 'cleanup']

function App() {
  const [page, setPage] = useState<StepKey>('start')
  // 설계에서 서버가 실제 계획을 돌려주면 여기 올려서 배포 화면이 그 계획을 그대로 승인하고, 운영·정리 화면도 같은 plan_id로
  // 조회하게 한다. 아직 없으면(설계를 서버 분석 없이 그냥 넘어온 경우) undefined로 두고, 각 화면이 자기 mock 값을 쓴다.
  const [design, setDesign] = useState<DesignResult | undefined>(undefined)
  const planId = design?.planId

  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step)) setPage(step)
  }

  if (page === 'design') return <DesignPageContainer onNavigate={handleNavigate} onDesignChange={setDesign} />
  if (page === 'deploy') return <DeployPageContainer design={design} onNavigate={handleNavigate} />
  if (page === 'ops') return <OpsPageContainer planId={planId} onNavigate={handleNavigate} />
  if (page === 'cleanup') return <CleanupPage planId={planId} onNavigate={handleNavigate} />
  // 시작 화면에서 새 프로젝트를 분석하거나 지우면 옛 설계 계획은 더 이상 승인 대상이 아니다(#213 리뷰).
  return <ProjectStartPage onNavigate={handleNavigate} onProjectChange={() => setDesign(undefined)} />
}

export default App
