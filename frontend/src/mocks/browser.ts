import { setupWorker } from 'msw/browser'
import { handlers } from './handlers.ts'

// 이 함수를 부른 새 화면의 요청만 가로챈다(옛 화면은 부르지 않는다). handlers에 없는 요청은 그대로 진짜 서버로 간다.
export function startWorker() {
  return setupWorker(...handlers).start({
    onUnhandledFrame: 'bypass',
  })
}
