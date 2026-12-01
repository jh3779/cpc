import agentIcon from '../../assets/agent-icon.svg'
import './AgentButton.css'

type AgentButtonProps = {
  isOpen: boolean
  onClick: () => void
}

export default function AgentButton({ isOpen, onClick }: AgentButtonProps) {
  return (
    <button type="button" className="ps-agent-button" aria-pressed={isOpen} onClick={onClick}>
      <img src={agentIcon} alt="" className="ps-agent-icon" />
      <span>Agent</span>
    </button>
  )
}
