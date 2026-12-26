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
        <span className="ps-agent-panel-title">
          Agent <span className="ps-agent-soon-inline">준비 중</span>
        </span>
        <button
          type="button"
          className="ps-agent-panel-close"
          aria-label="닫기"
          onClick={onClose}
        >
          ×
        </button>
      </div>
      <p className="ps-agent-panel-placeholder">아직 준비 중인 기능이에요. 내용이 정해지면 여기에서 CPC에게 물어볼 수 있어요.</p>
    </div>
  )
}
