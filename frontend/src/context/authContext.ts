import { createContext, useContext } from 'react'

export type AuthState = {
  user: { github_id: number; login: string } | null
  logout: () => void
}

// 로그인을 켠 서버에서 AuthGate가 채운다. 로그인을 쓰지 않으면 user는 null이다.
export const AuthContext = createContext<AuthState>({ user: null, logout: () => {} })

export function useAuth(): AuthState {
  return useContext(AuthContext)
}
