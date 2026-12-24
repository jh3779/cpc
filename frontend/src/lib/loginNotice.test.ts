import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { loginNotice } from './loginNotice.ts'

test('서버가 돌려보내는 로그인 실패 사유마다 안내가 있다', () => {
  const source = readFileSync(new URL('../../../code/server_guard/src/server_guard/web_auth.py', import.meta.url), 'utf8')
  const reasons = new Set([...source.matchAll(/LoginFailed\("([a-z_]+)"\)/g)].map((m) => m[1]))
  assert.ok(reasons.size > 0, '서버의 실패 사유를 읽지 못했다')
  for (const reason of reasons) assert.equal(loginNotice(`?login=${reason}`)?.tone, 'error', reason)
})

test('모르는 값은 안내하지 않는다', () => {
  for (const search of ['', '?login=', '?login=constructor', '?login=<b>x</b>']) assert.equal(loginNotice(search), null)
})
