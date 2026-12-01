import { useState } from 'react'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPageContainer from './pages/Design/DesignPageContainer'
import DeployPage from './pages/Deploy/DeployPage'
import CleanupPage from './pages/Cleanup/CleanupPage'
import type { StepKey } from './components/Sidebar/Sidebar'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy', 'cleanup']

function App() {
  const [page, setPage] = useState<StepKey>('start')
  // 설계에서 서버가 실제 plan_id를 돌려주면 여기 올려서 배포·정리 화면도 같은 plan_id를 쓰게 한다.
  // 아직 없으면(설계를 서버 분석 없이 그냥 넘어온 경우) undefined로 두고, 각 화면이 자기 mock planId를 쓴다.
  const [planId, setPlanId] = useState<string | undefined>(undefined)

  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step)) setPage(step)
  }

  if (page === 'design') return <DesignPageContainer onNavigate={handleNavigate} onPlanIdReady={setPlanId} />
  if (page === 'deploy') return <DeployPage planId={planId} onNavigate={handleNavigate} />
  if (page === 'cleanup') return <CleanupPage planId={planId} onNavigate={handleNavigate} />
  return <ProjectStartPage onNavigate={handleNavigate} />
}

export default App
