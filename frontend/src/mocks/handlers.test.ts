// 가짜 응답이 진짜 API를 가리지 않는지 확인한다: 서버에 이미 있는 경로는 가짜로 만들지 않는다.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { HttpHandler } from 'msw'
import { handlers } from './handlers.ts'

const API = new URL('../../../code/server_guard/src/server_guard/api.py', import.meta.url)

// 경로 변수의 이름은 달라도 같은 경로다: /api/ops/{plan_id}/stop = /api/ops/:id/stop
const shape = (method: string, path: string) =>
  `${method.toUpperCase()} ${path.replace(/^\*/, '').replace(/\{[^}]+\}|:[A-Za-z]\w*/g, ':x')}`

function serverRoutes(): Set<string> {
  const source = readFileSync(API, 'utf8')
  return new Set([...source.matchAll(/@app\.(get|post|put|patch|delete)\("([^"]+)"/g)].map((m) => shape(m[1], m[2])))
}

test('서버에 있는 API는 가짜 응답으로 만들지 않는다', () => {
  const real = serverRoutes()
  assert.ok(real.has('GET /api/auth/me') && real.has('POST /api/ops/:x/stop'), '서버 경로를 읽지 못했다')
  assert.ok(handlers.length > 0)
  for (const handler of handlers) {
    assert.ok(handler instanceof HttpHandler)
    const route = shape(String(handler.info.method), String(handler.info.path))
    assert.ok(!real.has(route), `${route}는 서버에 있다 — mocks/handlers.ts에서 지운다`)
  }
})
