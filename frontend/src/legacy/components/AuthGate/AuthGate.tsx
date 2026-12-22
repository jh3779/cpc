import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { getMe, logout } from '../../../lib/serverGuardApi'
import type { MeResponse } from '../../../lib/serverGuardApi'
import { AuthContext } from '../../context/authContext'
import './AuthGate.css'

const LOGIN_MESSAGE: Record<string, string> = {
  denied: '이 GitHub 계정은 아직 허용되지 않았어요. 관리자에게 숫자 ID 등록을 요청해 주세요.',
  failed: '로그인을 끝내지 못했어요. 다시 시도해 주세요.',
  out: '로그아웃했어요. 이 브라우저의 세션은 서버에서도 지웠어요.',
}

// 서버가 로그인을 켰을 때만(GET /api/auth/me의 enabled) 로그인 화면을 보여 준다. 꺼져 있으면 지금처럼 바로 화면을 연다.
// 판단은 서버가 한다 — 이 화면이 막지 않아도 서버는 세션 없는 요청을 401로 거절한다.
export default function AuthGate({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<MeResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [reason] = useState(() => new URLSearchParams(window.location.search).get('login'))

  useEffect(() => {
    if (reason) window.history.replaceState(null, '', window.location.pathname)
    getMe()
      .then(setMe)
      .catch(() => setError('서버에 연결하지 못했어요. 백엔드(uvicorn)가 실행 중인지 확인해 주세요.'))
  }, [reason])

  if (error) return <div className="ps-auth"><p className="ps-auth-note">{error}</p></div>
  if (!me) return <div className="ps-auth"><p className="ps-auth-note">확인 중…</p></div>
  if (!me.enabled) return <>{children}</>
  if (!me.user) {
    return (
      <div className="ps-auth">
        <div className="ps-auth-card">
          <p className="ps-auth-brand">CPC</p>
          <h1 className="ps-auth-title">로그인이 필요해요</h1>
          <p className="ps-auth-note">허용된 GitHub 계정으로만 쓸 수 있어요. 로그인하면 CPC GitHub App을 설치한 저장소의 목록과 내용을 읽기 전용으로 써요 — 토큰은 로그인한 동안 서버 메모리에만 두고 저장하지 않아요.</p>
          {reason && LOGIN_MESSAGE[reason] && (
            <p className={`ps-auth-note${reason === 'out' ? '' : ' ps-auth-note--error'}`}>{LOGIN_MESSAGE[reason]}</p>
          )}
          <a className="ps-auth-button" href="/api/auth/login">
            GitHub로 로그인
          </a>
        </div>
      </div>
    )
  }
  return (
    // 서버가 세션을 지웠을 때만 로그아웃 안내로 떠난다 — 실패(예: 기록 DB 잠김 503)면 세션이 남아 있으므로 이 화면에 남아 재시도하게 한다(#218 리뷰).
    <AuthContext.Provider value={{ user: me.user, logout: () => logout().then(() => window.location.assign('/?login=out')) }}>
      {children}
    </AuthContext.Provider>
  )
}
