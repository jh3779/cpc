import { createContext, useContext } from 'react'

// 가짜 응답이 켜져 있는가(개발 서버에서만 true)
export const MocksContext = createContext(false)

export function useMocksOn(): boolean {
  return useContext(MocksContext)
}
