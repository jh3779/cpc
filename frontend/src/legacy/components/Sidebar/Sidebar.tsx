import stepCheckIcon from '../../../assets/step-check-icon.svg'
import { useState } from 'react'
import { useAuth } from '../../context/authContext'
import { useStepGuard } from '../../context/stepGuardContext'
import { ApiError } from '../../../lib/apiClient'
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
  const guard = useStepGuard() // 「다음」 버튼과 같은 조건(lib/stepGuard)으로 막는다
  const [notice, setNotice] = useState<string | null>(null)
  const [loggingOut, setLoggingOut] = useState(false)
  const [logoutError, setLogoutError] = useState<string | null>(null)

  function select(step: StepKey) {
    const reason = guard(step)
    setNotice(reason)
    if (reason === null) onSelectStep?.(step)
  }

  function handleLogout() {
    setLoggingOut(true)
    setLogoutError(null)
    logout().catch((err: unknown) => {
      setLoggingOut(false)
      setLogoutError(err instanceof ApiError ? err.message : '로그아웃하지 못했어요. 서버 연결을 확인해 주세요.')
    })
  }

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
          const blockedReason = isActive ? null : guard(step.key)
          const blocked = blockedReason !== null
          return (
            <button
              key={step.key}
              type="button"
              className={`ps-step${isActive ? ' ps-step--active' : ''}${blocked ? ' ps-step--blocked' : ''}`}
              aria-disabled={blocked}
              title={blockedReason ?? undefined}
              onClick={() => select(step.key)}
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
                {/* 막힌 이유는 툴팁만이 아니라 단계 아래에 보이게 적는다(긴 문장은 두 줄로 줄이고 전체는 title에) */}
                {blockedReason && <span className="ps-step-subtitle ps-step-reason">{blockedReason}</span>}
              </div>
            </button>
          )
        })}
      </nav>
      {notice && (
        <p className="ps-step-notice" role="status">
          {notice}
        </p>
      )}
      <div className="ps-sidebar-bottom">
        {user && (
          <div className="ps-account">
            <p className="ps-account-label">내 계정</p>
            <p className="ps-account-name">@{user.login}</p>
            <button type="button" className="ps-account-logout" disabled={loggingOut} onClick={handleLogout}>
              {loggingOut ? '로그아웃 중…' : logoutError ? '로그아웃 다시 시도' : '로그아웃'}
            </button>
            {logoutError && (
              <p className="ps-account-error" role="alert">
                {logoutError}
              </p>
            )}
          </div>
        )}
        <div className="ps-tagline">
          <p className="ps-tagline-title">아이디어에서 운영까지</p>
          <p className="ps-tagline-sub">CPC가 함께 준비할게요.</p>
        </div>
      </div>
    </aside>
  )
}
