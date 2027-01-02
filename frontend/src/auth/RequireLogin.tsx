import { Navigate, Outlet } from 'react-router'
import { useAuth } from './useAuth'
import { memberGate } from './loginGate'
import Loading from '../components/Loading/Loading'

// 로그인해야 보는 화면을 감싼다. 화면 안내일 뿐이고, 실제 차단은 서버가 한다.
function RequireLogin() {
  const gate = memberGate(useAuth())
  if (gate === 'wait') return <Loading />
  return gate === 'show' ? <Outlet /> : <Navigate to="/" replace />
}

export default RequireLogin
