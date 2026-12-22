import agentIcon from '../../../assets/agent-icon.svg'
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
      {/* 패널 내용이 아직 없다 — 눌러 보기 전에도 준비 중인 기능임을 보인다 */}
      <span className="ps-agent-soon">준비 중</span>
    </button>
  )
}
