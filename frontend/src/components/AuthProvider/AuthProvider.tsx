import { useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { AuthContext } from '../../hooks/useAuth'
import type { AuthState } from '../../hooks/useAuth'
import { getMe } from '../../lib/serverGuardApi'
import type { MeResponse } from '../../lib/serverGuardApi'

// 로그인 상태를 한 번 읽어 모든 화면에 나눠 준다. 실제 차단은 서버가 한다(세션 없는 요청은 401).
function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<MeResponse | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let ignore = false
    getMe().then(
      (value) => !ignore && setMe(value),
      () => !ignore && setFailed(true),
    )
    return () => {
      ignore = true
    }
  }, [])

  const value = useMemo<AuthState>(
    () => ({
      status: me ? 'ready' : failed ? 'error' : 'loading',
      enabled: me?.enabled ?? false,
      user: me?.user ?? null,
    }),
    [me, failed],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export default AuthProvider
