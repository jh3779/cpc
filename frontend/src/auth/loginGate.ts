import { loginNotice } from './loginNotice.ts'
import type { AuthState } from './useAuth'

// wait: 로그인 확인 중 · show: 화면을 보여 줌 · leave: 다른 주소로 보냄
export type Gate = 'wait' | 'show' | 'leave'

// 로그인해야 보는 화면(홈 등). 로그인을 쓰지 않는 서버(로컬)에서는 그냥 보여 준다.
// failed: 로그인 여부를 몰라 주소를 그대로 둔다. 늦게 답이 오면 그 자리에서 화면이 열린다.
export function memberGate({ status, enabled, user }: AuthState): Gate | 'failed' {
  if (status === 'loading') return 'wait'
  if (status === 'error') return 'failed'
  return user || !enabled ? 'show' : 'leave'
}

// 로그인 전에 보는 화면(랜딩). 보여 줄 로그인·초대 안내(?login=)가 있으면 로그인했어도 남아서 읽게 한다.
export function guestGate({ status, user }: AuthState, search: string): Gate {
  if (status === 'loading') return 'wait'
  return user && !loginNotice(search) ? 'leave' : 'show'
}
