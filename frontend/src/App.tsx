import { useState } from 'react'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPageContainer from './pages/Design/DesignPageContainer'
import DeployPageContainer from './pages/Deploy/DeployPageContainer'
import OpsPageContainer from './pages/Ops/OpsPageContainer'
import type { StepKey } from './components/Sidebar/Sidebar'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy', 'ops']

function App() {
  const [page, setPage] = useState<StepKey>('start')

  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step)) setPage(step)
  }

  if (page === 'design') return <DesignPageContainer onNavigate={handleNavigate} />
  if (page === 'deploy') return <DeployPageContainer onNavigate={handleNavigate} />
  if (page === 'ops') return <OpsPageContainer onNavigate={handleNavigate} />
  return <ProjectStartPage onNavigate={handleNavigate} />
}

export default App
