import stepCheckIcon from '../../assets/step-check-icon.svg'
import { useAuth } from '../../context/authContext'
import './Sidebar.css'

export type StepKey = 'start' | 'design' | 'deploy' | 'ops' | 'cleanup'

const STEPS: { key: StepKey; label: string; dotColor: string }[] = [
  { key: 'start', label: '프로젝트 시작', dotColor: '#10171f' },
  { key: 'design', label: '설계', dotColor: '#ecebfd' },
  { key: 'deploy', label: '배포', dotColor: '#f3e4fd' },
  { key: 'ops', label: '운영', dotColor: '#cee9fc' },
  { key: 'cleanup', label: '정리', dotColor: '#fbe8c6' },
]

type SidebarProps = {
  activeStep: StepKey
  completedSteps?: StepKey[]
  activeStepSubtitle?: string
  onSelectStep?: (step: StepKey) => void
}

export default function Sidebar({
  activeStep,
  completedSteps = [],
  activeStepSubtitle,
  onSelectStep,
}: SidebarProps) {
  const { user, logout } = useAuth()
  return (
    <aside className="ps-sidebar">
      <div className="ps-brand">
        <p className="ps-brand-name">CPC</p>
        <p className="ps-brand-sub">Claude Pit Crew</p>
      </div>
      <nav className="ps-steps">
        {STEPS.map((step) => {
          const isActive = step.key === activeStep
          const isDone = completedSteps.includes(step.key)
          return (
            <button
              key={step.key}
              type="button"
              className={`ps-step${isActive ? ' ps-step--active' : ''}`}
              onClick={() => onSelectStep?.(step.key)}
            >
              <span className="ps-step-dot" style={{ backgroundColor: step.dotColor }} />
              <div className="ps-step-text">
                <span className="ps-step-row">
                  <span className="ps-step-label">{step.label}</span>
                  {isDone && <img src={stepCheckIcon} alt="완료" className="ps-step-check" />}
                </span>
                {isActive && activeStepSubtitle && (
                  <span className="ps-step-subtitle">{activeStepSubtitle}</span>
                )}
              </div>
            </button>
          )
        })}
      </nav>
      {user && (
        <div className="ps-account">
          <p className="ps-account-label">내 계정</p>
          <p className="ps-account-name">@{user.login}</p>
          <button type="button" className="ps-account-logout" onClick={logout}>
            로그아웃
          </button>
        </div>
      )}
      <div className="ps-tagline">
        <p className="ps-tagline-title">아이디어에서 운영까지</p>
        <p className="ps-tagline-sub">CPC가 함께 준비할게요.</p>
      </div>
    </aside>
  )
}
