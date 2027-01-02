import { Link, Navigate, Outlet } from 'react-router'
import { useAuth } from './useAuth'
import { memberGate } from './loginGate'
import Loading from '../components/Loading/Loading'

// 로그인해야 보는 화면을 감싼다. 화면 안내일 뿐이고, 실제 차단은 서버가 한다.
function RequireLogin() {
  const gate = memberGate(useAuth())
  if (gate === 'wait') return <Loading />
  if (gate === 'failed') {
    return (
      <main className="grid min-h-dvh place-content-center justify-items-center gap-3 p-6 text-center">
        <h1 className="text-2xl font-bold">로그인 상태를 확인하지 못했어요</h1>
        <p className="text-muted">잠시 뒤 새로고침해 주세요.</p>
        <Link to="/" className="text-primary-ink underline">
          처음으로
        </Link>
      </main>
    )
  }
  return gate === 'show' ? <Outlet /> : <Navigate to="/" replace />
}

export default RequireLogin
