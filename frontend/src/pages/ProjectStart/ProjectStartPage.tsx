import { useState } from 'react'
import type { DragEvent } from 'react'
import agentIcon from './assets/agent-icon.svg'
import './ProjectStartPage.css'

type StepKey = 'start' | 'design' | 'deploy' | 'ops' | 'cleanup'
type Tab = 'source' | 'goal'
type SourceType = 'manual' | 'file' | null

function formatFileSize(bytes: number) {
  if (bytes < 1024) return `${bytes}B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)}MB`
}

const STEPS: { key: StepKey; label: string; dotColor: string }[] = [
  { key: 'start', label: '프로젝트 시작', dotColor: '#10171f' },
  { key: 'design', label: '설계', dotColor: '#ecebfd' },
  { key: 'deploy', label: '배포', dotColor: '#f3e4fd' },
  { key: 'ops', label: '운영', dotColor: '#cee9fc' },
  { key: 'cleanup', label: '정리', dotColor: '#fbe8c6' },
]

function Sidebar() {
  return (
    <aside className="ps-sidebar">
      <div className="ps-brand">
        <p className="ps-brand-name">CPC</p>
        <p className="ps-brand-sub">Cloud Pit Crew</p>
      </div>
      <nav className="ps-steps">
        {STEPS.map((step) => (
          <div
            key={step.key}
            className={`ps-step${step.key === 'start' ? ' ps-step--active' : ''}`}
          >
            <span
              className="ps-step-dot"
              style={{ backgroundColor: step.dotColor }}
            />
            <span className="ps-step-label">{step.label}</span>
          </div>
        ))}
      </nav>
      <div className="ps-tagline">
        <p className="ps-tagline-title">아이디어에서 운영까지</p>
        <p className="ps-tagline-sub">CPC가 함께 준비할게요.</p>
      </div>
    </aside>
  )
}

function ProgressTabs({
  activeTab,
  onSelect,
}: {
  activeTab: Tab
  onSelect: (tab: Tab) => void
}) {
  return (
    <div className="ps-progress">
      <button
        type="button"
        className={`ps-progress-tab${activeTab === 'source' ? ' ps-progress-tab--active' : ''}`}
        onClick={() => onSelect('source')}
      >
        <span className="ps-progress-label">소스 선택</span>
        <span className="ps-progress-bar" />
      </button>
      <button
        type="button"
        className={`ps-progress-tab${activeTab === 'goal' ? ' ps-progress-tab--active' : ''}`}
        onClick={() => onSelect('goal')}
      >
        <span className="ps-progress-label">목표 확인</span>
        <span className="ps-progress-bar" />
      </button>
    </div>
  )
}

function SourceSelection({
  selectedFile,
  onSelectManual,
  onSelectFile,
  onClearFile,
  onContinue,
}: {
  selectedFile: File | null
  onSelectManual: () => void
  onSelectFile: (file: File) => void
  onClearFile: () => void
  onContinue: () => void
}) {
  const [isDragOver, setIsDragOver] = useState(false)

  function handleDrop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault()
    setIsDragOver(false)
    const file = event.dataTransfer.files[0]
    if (file) onSelectFile(file)
  }

  return (
    <>
      <div className="ps-card ps-card--source">
        <p className="ps-card-title">프로젝트를 어떻게 알려줄까요?</p>
        <div className="ps-source-options">
          <button type="button" className="ps-source-option" disabled>
            <span className="ps-source-option-title">GitHub</span>
            <span className="ps-source-option-sub">저장소로 시작</span>
          </button>
          <label
            className={`ps-source-option${selectedFile ? ' ps-source-option--selected' : ''}${isDragOver ? ' ps-source-option--drag-over' : ''}`}
            onDragOver={(event) => {
              event.preventDefault()
              setIsDragOver(true)
            }}
            onDragLeave={() => setIsDragOver(false)}
            onDrop={handleDrop}
          >
            <span className="ps-source-option-title">파일 업로드</span>
            <span className="ps-source-option-sub">
              {selectedFile
                ? `${selectedFile.name} · ${formatFileSize(selectedFile.size)}`
                : '파일로 시작 · 클릭하거나 끌어다 놓으세요'}
            </span>
            <input
              type="file"
              className="ps-source-file-input"
              onChange={(event) => {
                const file = event.target.files?.[0]
                if (file) onSelectFile(file)
              }}
            />
            {selectedFile && (
              <button
                type="button"
                className="ps-source-file-clear"
                aria-label="선택한 파일 지우기"
                onClick={(event) => {
                  event.preventDefault()
                  event.stopPropagation()
                  onClearFile()
                }}
              >
                ×
              </button>
            )}
          </label>
          <button
            type="button"
            className="ps-source-option ps-source-option--active"
            onClick={onSelectManual}
          >
            <span className="ps-source-option-title">직접 설명</span>
            <span className="ps-source-option-sub">예시로 목표 확인 →</span>
          </button>
        </div>
        <p className="ps-card-note">
          직접 설명은 실제 입력 없이 목표 확인 예시로 이동하는 시연이에요.
        </p>
      </div>
      <button
        type="button"
        className="ps-next-collapsed"
        disabled={!selectedFile}
        onClick={onContinue}
      >
        <span>다음 · 목표 확인</span>
        <span className="ps-next-chevron">⌄</span>
      </button>
      <p className="ps-footnote">AWS 연결은 배포 전에 확인해요</p>
      <p className="ps-footnote">GitHub는 아직 연결되지 않은 디자인 선택지예요.</p>
    </>
  )
}

function GoalConfirmation({
  sourceType,
  selectedFile,
  onBack,
}: {
  sourceType: SourceType
  selectedFile: File | null
  onBack: () => void
}) {
  const sourceSummary =
    sourceType === 'file' && selectedFile
      ? `선택한 소스 · 파일 업로드 · ${selectedFile.name}`
      : '선택한 소스 · 직접 설명 (예시)'

  return (
    <>
      <div className="ps-source-summary">{sourceSummary}</div>
      <div className="ps-card ps-card--goal">
        <p className="ps-card-title">목표를 확인해 주세요</p>
        <div className="ps-goal-fields">
          <div className="ps-goal-field">
            <p className="ps-goal-field-label">목적</p>
            <div className="ps-goal-field-value">팀 테스트</div>
          </div>
          <div className="ps-goal-field">
            <p className="ps-goal-field-label">기간</p>
            <div className="ps-goal-field-value">7일</div>
          </div>
          <div className="ps-goal-field">
            <p className="ps-goal-field-label">희망 예산</p>
            <div className="ps-goal-field-value">$10</div>
          </div>
        </div>
        <p className="ps-card-note">
          예시 목표예요. $10은 희망 예산이며 실제 예상 요금은 아직 미산정이에요.
        </p>
      </div>
      <button type="button" className="ps-back-button" onClick={onBack}>
        이전
      </button>
      <p className="ps-footnote">AWS 연결은 배포 전에 확인해요</p>
      <p className="ps-footnote">
        화면 이동을 보여주는 예시이며 실제 입력·저장·서비스 연결은 실행하지 않아요.
      </p>
    </>
  )
}

export default function ProjectStartPage() {
  const [activeTab, setActiveTab] = useState<Tab>('source')
  const [sourceType, setSourceType] = useState<SourceType>(null)
  const [selectedFile, setSelectedFile] = useState<File | null>(null)

  return (
    <div className="ps-screen">
      <Sidebar />
      <main className="ps-main">
        <div className="ps-header">
          <h1 className="ps-title">프로젝트 시작</h1>
          <div className="ps-summary-chip">팀 테스트 · 7일 · $10</div>
        </div>
        <ProgressTabs activeTab={activeTab} onSelect={setActiveTab} />
        {activeTab === 'source' ? (
          <SourceSelection
            selectedFile={selectedFile}
            onSelectManual={() => {
              setSourceType('manual')
              setActiveTab('goal')
            }}
            onSelectFile={(file) => {
              setSourceType('file')
              setSelectedFile(file)
            }}
            onClearFile={() => {
              setSourceType(null)
              setSelectedFile(null)
            }}
            onContinue={() => setActiveTab('goal')}
          />
        ) : (
          <GoalConfirmation
            sourceType={sourceType}
            selectedFile={selectedFile}
            onBack={() => setActiveTab('source')}
          />
        )}
      </main>
      <button type="button" className="ps-agent-button">
        <img src={agentIcon} alt="" className="ps-agent-icon" />
        <span>Agent</span>
      </button>
    </div>
  )
}
