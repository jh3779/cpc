import { createContext, useContext } from 'react'

export type AuthState = {
  status: 'loading' | 'error' | 'ready' // error: 서버에 닿지 못해 로그인 여부를 모른다
  enabled: boolean // 이 서버가 로그인을 쓰는가. 끈 서버(로컬)는 로그인 없이 바로 쓴다
  user: { github_id: number; login: string } | null
  retry: () => void
}

export const AuthContext = createContext<AuthState>({ status: 'loading', enabled: false, user: null, retry: () => {} })

export function useAuth(): AuthState {
  return useContext(AuthContext)
}
