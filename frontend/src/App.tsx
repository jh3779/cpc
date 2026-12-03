import { useState } from 'react'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPageContainer from './pages/Design/DesignPageContainer'
import DeployPageContainer from './pages/Deploy/DeployPageContainer'
import OpsPageContainer from './pages/Ops/OpsPageContainer'
import CleanupPage from './pages/Cleanup/CleanupPage'
import type { StepKey } from './components/Sidebar/Sidebar'
import { useCurrentWork } from './hooks/useCurrentWork'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy', 'ops', 'cleanup']

function App() {
  const [page, setPage] = useState<StepKey>('start')
  // 지금 다루는 프로젝트 하나(분석 → 설계 계획). 배포 화면은 이 계획을 그대로 승인하고, 운영·정리 화면도 같은 plan_id로 조회한다.
  // 아직 없으면(분석 없이 넘어온 경우) undefined로 두고, 각 화면이 자기 mock 값을 쓴다.
  const { work, design, setAnalysis, analyzePath, setAppSource } = useCurrentWork()
  const planId = design?.planId

  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step)) setPage(step)
  }

  if (page === 'design') {
    return <DesignPageContainer work={work} onAnalyzePath={analyzePath} onAppSource={setAppSource} onNavigate={handleNavigate} />
  }
  if (page === 'deploy') return <DeployPageContainer design={design} onNavigate={handleNavigate} />
  if (page === 'ops') return <OpsPageContainer planId={planId} onNavigate={handleNavigate} />
  if (page === 'cleanup') return <CleanupPage planId={planId} onNavigate={handleNavigate} />
  return <ProjectStartPage onNavigate={handleNavigate} onAnalysisChange={setAnalysis} />
}

export default App
