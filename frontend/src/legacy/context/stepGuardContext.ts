import { createContext, useContext } from 'react'
import type { StepKey } from '../components/Sidebar/Sidebar'

// App이 lib/stepGuard의 조건으로 채운다. App 밖(화면 단독 미리보기)에서는 막지 않는다.
export type StepGuard = (step: StepKey) => string | null
export const StepGuardContext = createContext<StepGuard>(() => null)

export function useStepGuard(): StepGuard {
  return useContext(StepGuardContext)
}
