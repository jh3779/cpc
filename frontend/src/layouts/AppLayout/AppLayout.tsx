import type { ReactNode } from 'react'
import { AgentPanelProvider } from '../../context/AgentPanelContext'
import { useAgentPanel } from '../../hooks/useAgentPanel'
import Sidebar from '../../components/Sidebar/Sidebar'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import AgentButton from '../../components/AgentButton/AgentButton'
import AgentPanel from '../../components/AgentPanel/AgentPanel'
import './AppLayout.css'

type AppLayoutProps = {
  activeStep: StepKey
  children: ReactNode
}

export default function AppLayout({ activeStep, children }: AppLayoutProps) {
  return (
    <AgentPanelProvider>
      <AppLayoutContent activeStep={activeStep}>{children}</AppLayoutContent>
    </AgentPanelProvider>
  )
}

function AppLayoutContent({ activeStep, children }: AppLayoutProps) {
  const { isOpen, toggle, close } = useAgentPanel()

  return (
    <div className="ps-screen">
      <Sidebar activeStep={activeStep} />
      <main className="ps-main">{children}</main>
      <AgentPanel isOpen={isOpen} onClose={close} />
      <AgentButton isOpen={isOpen} onClick={toggle} />
    </div>
  )
}
