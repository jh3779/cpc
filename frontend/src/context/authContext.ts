import { createContext, useContext } from 'react'

export type AuthState = {
  user: { github_id: number; login: string } | null
  logout: () => Promise<void> // 서버가 세션을 지운 뒤에만 화면을 떠난다. 실패하면 거절(호출한 쪽이 오류·재시도를 보여 준다)
}

// 로그인을 켠 서버에서 AuthGate가 채운다. 로그인을 쓰지 않으면 user는 null이다.
export const AuthContext = createContext<AuthState>({ user: null, logout: async () => {} })

export function useAuth(): AuthState {
  return useContext(AuthContext)
}
