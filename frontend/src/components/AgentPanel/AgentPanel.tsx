import './AgentPanel.css'

type AgentPanelProps = {
  isOpen: boolean
  onClose: () => void
}

export default function AgentPanel({ isOpen, onClose }: AgentPanelProps) {
  if (!isOpen) return null

  return (
    <div className="ps-agent-panel" role="dialog" aria-label="Agent">
      <div className="ps-agent-panel-header">
        <span className="ps-agent-panel-title">Agent</span>
        <button
          type="button"
          className="ps-agent-panel-close"
          aria-label="닫기"
          onClick={onClose}
        >
          ×
        </button>
      </div>
      <p className="ps-agent-panel-placeholder">아직 내용이 정해지지 않은 패널이에요.</p>
    </div>
  )
}
