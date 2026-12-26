import { Link, Navigate, useParams } from 'react-router'
import TeardownCard from '../../components/TeardownCard/TeardownCard'
import { useAuth } from '../../hooks/useAuth'
import { usePageTitle } from '../../hooks/usePageTitle'

// 배포 진행 화면. 지금은 확정된 「자원 지우기」 영역만 있다 — 나머지는 시안이 확정되면 더한다.
function DeployPage() {
  const { planId = '' } = useParams()
  const { status, enabled, user } = useAuth()
  usePageTitle('배포 진행')

  if (status === 'loading') return <p className="p-6 text-muted">확인 중…</p>
  if (enabled && !user) return <Navigate to="/" replace />

  return (
    <main className="mx-auto max-w-3xl p-6 max-desktop:p-4">
      <Link to="/projects" className="text-caption text-primary-ink underline">
        ‹ 프로젝트 홈
      </Link>
      <h1 className="mt-3 text-2xl font-bold">배포 진행</h1>
      <TeardownCard key={planId} planId={planId} />
    </main>
  )
}

export default DeployPage
