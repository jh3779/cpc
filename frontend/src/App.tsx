import { useState } from 'react'
import ProjectStartPage from './pages/ProjectStart/ProjectStartPage'
import DesignPage from './pages/Design/DesignPage'
import DeployPage from './pages/Deploy/DeployPage'
import type { StepKey } from './components/Sidebar/Sidebar'

const IMPLEMENTED_STEPS: StepKey[] = ['start', 'design', 'deploy']

function App() {
  const [page, setPage] = useState<StepKey>('start')

  function handleNavigate(step: StepKey) {
    if (IMPLEMENTED_STEPS.includes(step)) setPage(step)
  }

  if (page === 'design') return <DesignPage onNavigate={handleNavigate} />
  if (page === 'deploy') return <DeployPage onNavigate={handleNavigate} />
  return <ProjectStartPage onNavigate={handleNavigate} />
}

export default App
