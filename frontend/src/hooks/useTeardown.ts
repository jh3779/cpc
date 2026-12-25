import { useCallback, useEffect, useRef, useState } from 'react'
import { getTeardown, startTeardown } from '../lib/serverGuardApi'
import { EMPTY_TEARDOWN_VIEW, createTeardownController } from '../lib/teardown'
import { freshBackendGuard } from './useBackendMode'

/** 한 계획의 되돌리기 상태. 삭제가 돌거나 기록이 남은 동안 스스로 다시 묻는다.
 * 요청 직전 서버 모드를 다시 확인하므로, 화면은 `useBackendMode()`로 모드를 함께 보여야 한다. */
export function useTeardown(planId: string) {
  const [state, setState] = useState({ planId, view: EMPTY_TEARDOWN_VIEW })
  const controller = useRef<ReturnType<typeof createTeardownController> | null>(null)

  useEffect(() => {
    const next = createTeardownController({
      get: () => getTeardown(planId),
      start: async (mfaCode) => startTeardown(planId, await freshBackendGuard(), mfaCode),
      onChange: (view) => setState({ planId, view }),
    })
    controller.current = next
    void next.refresh()
    return () => next.dispose()
  }, [planId])

  const requestTeardown = useCallback((mfaCode?: string) => void controller.current?.requestTeardown(mfaCode), [])
  const refresh = useCallback(() => void controller.current?.refresh(), [])

  // 계획이 바뀐 직후에는 앞 계획의 상태를 보이지 않는다
  return { ...(state.planId === planId ? state.view : EMPTY_TEARDOWN_VIEW), requestTeardown, refresh }
}
