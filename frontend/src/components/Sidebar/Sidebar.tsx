import './Sidebar.css'

export type StepKey = 'start' | 'design' | 'deploy' | 'ops' | 'cleanup'

const STEPS: { key: StepKey; label: string; dotColor: string }[] = [
  { key: 'start', label: '프로젝트 시작', dotColor: '#10171f' },
  { key: 'design', label: '설계', dotColor: '#ecebfd' },
  { key: 'deploy', label: '배포', dotColor: '#f3e4fd' },
  { key: 'ops', label: '운영', dotColor: '#cee9fc' },
  { key: 'cleanup', label: '정리', dotColor: '#fbe8c6' },
]

export default function Sidebar({ activeStep }: { activeStep: StepKey }) {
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
            className={`ps-step${step.key === activeStep ? ' ps-step--active' : ''}`}
          >
            <span className="ps-step-dot" style={{ backgroundColor: step.dotColor }} />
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
