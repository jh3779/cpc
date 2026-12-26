import { setupWorker } from 'msw/browser'
import { handlers } from './handlers'

// 새 화면을 띄우기 전에 개발 서버에서만(import.meta.env.DEV) 부른다. handlers에 없는 요청은 진짜 서버로 간다.
export function startMocks() {
  return setupWorker(...handlers).start({ onUnhandledFrame: 'bypass' })
}
