import { useState } from 'react'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPageContainer from './pages/Design/DesignPageContainer'
import DeployPageContainer from './pages/Deploy/DeployPageContainer'
import OpsPageContainer from './pages/Ops/OpsPageContainer'
import CleanupPage from './pages/Cleanup/CleanupPage'
import type { StepKey } from './components/Sidebar/Sidebar'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy', 'ops', 'cleanup']

function App() {
  const [page, setPage] = useState<StepKey>('start')
  // 설계에서 서버가 실제 plan_id·지문을 돌려주면 여기 올려서 배포·운영·정리 화면도 같은 plan_id로
  // 승인·조회하게 한다. 아직 없으면(설계를 서버 분석 없이 그냥 넘어온 경우) undefined로 두고,
  // 각 화면이 자기 mock 값을 쓴다.
  const [planId, setPlanId] = useState<string | undefined>(undefined)
  const [digest, setDigest] = useState<string | undefined>(undefined)

  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step)) setPage(step)
  }

  function handlePlanIdReady(nextPlanId: string, nextDigest: string) {
    setPlanId(nextPlanId)
    setDigest(nextDigest)
  }

  if (page === 'design') return <DesignPageContainer onNavigate={handleNavigate} onPlanIdReady={handlePlanIdReady} />
  if (page === 'deploy') {
    return <DeployPageContainer planId={planId} digest={digest} onNavigate={handleNavigate} />
  }
  if (page === 'ops') return <OpsPageContainer planId={planId} onNavigate={handleNavigate} />
  if (page === 'cleanup') return <CleanupPage planId={planId} onNavigate={handleNavigate} />
  return <ProjectStartPage onNavigate={handleNavigate} />
}

export default App
