import assert from 'node:assert/strict'
import { test } from 'node:test'
import { checkLogin } from './checkLogin.ts'

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

function run(read: () => Promise<string>, limitMs: number) {
  const told: string[] = []
  const stop = checkLogin(read, (value) => told.push(value), () => told.push('실패'), limitMs)
  return { told, stop }
}

test('제때 온 답과 실패는 한 번만 알린다', async () => {
  const ok = run(async () => '답', 20)
  const bad = run(() => Promise.reject(new Error('끊김')), 20)
  await wait(60)
  assert.deepEqual(ok.told, ['답'])
  assert.deepEqual(bad.told, ['실패'])
})

test('답이 끝내 오지 않으면 제한 시간 뒤 실패로 알린다', async () => {
  const { told } = run(() => new Promise(() => {}), 20)
  assert.deepEqual(told, [])
  await wait(60)
  assert.deepEqual(told, ['실패'])
})

test('제한 시간을 넘겨 온 답도 알린다', async () => {
  let answer: (value: string) => void = () => {}
  const { told } = run(() => new Promise((resolve) => (answer = resolve)), 20)
  await wait(60)
  answer('늦은 답')
  await wait(0)
  assert.deepEqual(told, ['실패', '늦은 답'])
})

test('멈춘 뒤에는 알리지 않는다', async () => {
  const late = run(() => new Promise(() => {}), 20)
  const answered = run(async () => '답', 20)
  late.stop()
  answered.stop()
  await wait(60)
  assert.deepEqual([...late.told, ...answered.told], [])
})
