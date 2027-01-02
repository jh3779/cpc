import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { AuthState } from './useAuth.ts'
import { checkLogin } from './checkLogin.ts'
import { guestGate, memberGate } from './loginGate.ts'

const user = { github_id: 1, login: 'example-user' }
const loading: AuthState = { status: 'loading', enabled: false, user: null }
const member: AuthState = { status: 'ready', enabled: true, user }
const guest: AuthState = { status: 'ready', enabled: true, user: null }
const noLogin: AuthState = { status: 'ready', enabled: false, user: null }
const failed: AuthState = { status: 'error', enabled: false, user: null }

test('홈은 로그인한 사람과 로그인을 쓰지 않는 서버에서만 보인다', () => {
  assert.equal(memberGate(loading), 'wait')
  assert.equal(memberGate(member), 'show')
  assert.equal(memberGate(noLogin), 'show')
  assert.equal(memberGate(guest), 'leave')
})

test('홈은 로그인 확인에 실패하면 주소를 그대로 둔다', () => {
  assert.equal(memberGate(failed), 'failed')
})

test('홈은 제한 시간을 넘긴 뒤 온 답에 맞춰 열리거나 랜딩으로 보낸다', async () => {
  for (const [answer, expected] of [[noLogin, 'show'], [member, 'show'], [guest, 'leave']] as const) {
    const gates: string[] = []
    await new Promise<void>((done) => {
      const read = () => new Promise<AuthState>((resolve) => setTimeout(() => resolve(answer), 40))
      const onReady = (state: AuthState) => {
        gates.push(memberGate(state))
        done()
      }
      checkLogin(read, onReady, () => gates.push(memberGate(failed)), 10)
    })
    assert.deepEqual(gates, ['failed', expected])
  }
})

test('랜딩은 로그인한 사람만 홈으로 보낸다', () => {
  assert.equal(guestGate(loading, ''), 'wait')
  assert.equal(guestGate(member, ''), 'leave')
  assert.equal(guestGate(noLogin, ''), 'show')
  assert.equal(guestGate(guest, ''), 'show')
  assert.equal(guestGate(failed, ''), 'show')
})

test('로그인·초대 안내가 있으면 로그인한 사람도 랜딩에 남는다', () => {
  assert.equal(guestGate(member, '?login=invite_name'), 'show')
  assert.equal(guestGate(member, '?login=failed'), 'show')
})

test('보여 줄 안내가 없으면 로그인한 사람은 홈으로 간다', () => {
  for (const search of ['?login=', '?login=unknown', '?other=1']) assert.equal(guestGate(member, search), 'leave', search)
})
