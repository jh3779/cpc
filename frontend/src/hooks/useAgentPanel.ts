import { useContext } from 'react'
import { AgentPanelContext } from '../legacy/context/AgentPanelContext'

export function useAgentPanel() {
  const context = useContext(AgentPanelContext)
  if (!context) {
    throw new Error('useAgentPanel must be used within an AgentPanelProvider')
  }
  return context
}
