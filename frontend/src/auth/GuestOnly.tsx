import { Navigate, Outlet, useLocation } from 'react-router'
import { useAuth } from './useAuth'
import { guestGate } from './loginGate'
import Loading from '../components/Loading/Loading'

// 로그인 전에 보는 화면을 감싼다. 이미 로그인했으면 홈으로 보낸다.
function GuestOnly() {
  const { search } = useLocation()
  const gate = guestGate(useAuth(), search)
  if (gate === 'wait') return <Loading />
  return gate === 'show' ? <Outlet /> : <Navigate to="/projects" replace />
}

export default GuestOnly
