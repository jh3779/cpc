import { useState } from 'react'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPageContainer from './pages/Design/DesignPageContainer'
import DeployPage from './pages/Deploy/DeployPage'
import CleanupPage from './pages/Cleanup/CleanupPage'
import type { StepKey } from './components/Sidebar/Sidebar'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy', 'cleanup']

function App() {
  const [page, setPage] = useState<StepKey>('start')

  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step)) setPage(step)
  }

  if (page === 'design') return <DesignPageContainer onNavigate={handleNavigate} />
  if (page === 'deploy') return <DeployPage onNavigate={handleNavigate} />
  if (page === 'cleanup') return <CleanupPage onNavigate={handleNavigate} />
  return <ProjectStartPage onNavigate={handleNavigate} />
}

export default App
