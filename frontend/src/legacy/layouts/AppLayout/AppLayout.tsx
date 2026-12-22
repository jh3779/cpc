import type { ReactNode } from 'react'
import { AgentPanelProvider } from '../../context/AgentPanelContext'
import { useAgentPanel } from '../../../hooks/useAgentPanel'
import Sidebar from '../../components/Sidebar/Sidebar'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import AgentButton from '../../components/AgentButton/AgentButton'
import AgentPanel from '../../components/AgentPanel/AgentPanel'
import './AppLayout.css'
import './narrow.css'

type AppLayoutProps = {
  activeStep: StepKey
  completedSteps?: StepKey[]
  activeStepSubtitle?: string
  onSelectStep?: (step: StepKey) => void
  children: ReactNode
}

export default function AppLayout(props: AppLayoutProps) {
  return (
    <AgentPanelProvider>
      <AppLayoutContent {...props} />
    </AgentPanelProvider>
  )
}

function AppLayoutContent({
  activeStep,
  completedSteps,
  activeStepSubtitle,
  onSelectStep,
  children,
}: AppLayoutProps) {
  const { isOpen, toggle, close } = useAgentPanel()

  return (
    <div className="ps-screen">
      <Sidebar
        activeStep={activeStep}
        completedSteps={completedSteps}
        activeStepSubtitle={activeStepSubtitle}
        onSelectStep={onSelectStep}
      />
      <main className="ps-main">{children}</main>
      <AgentPanel isOpen={isOpen} onClose={close} />
      <AgentButton isOpen={isOpen} onClick={toggle} />
    </div>
  )
}
