import { setupWorker } from 'msw/browser'
import { handlers } from './handlers.ts'

// 범위를 /new/로 좁혀 기본 주소의 옛 화면은 가로채지 않는다. 여기 없는 요청은 그대로 진짜 서버로 간다.
export function startWorker() {
  return setupWorker(...handlers).start({
    onUnhandledFrame: 'bypass',
    serviceWorker: { options: { scope: '/new/' } },
  })
}
