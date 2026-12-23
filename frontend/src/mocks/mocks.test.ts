// MSW 세팅이 의도대로 연결됐는지 확인한다: 개발 서버에만 켜지고, 가짜 응답이 없는 요청은 진짜 서버로 간다.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { getResponse, http, HttpResponse } from 'msw'
import { resolveConfig } from 'vite'
import { handlers } from './handlers.ts'

const configFile = fileURLToPath(new URL('../../vite.config.ts', import.meta.url))

async function pluginNames(command: 'serve' | 'build'): Promise<string[]> {
  const config = await resolveConfig({ configFile, logLevel: 'silent' }, command)
  return config.plugins.map((plugin) => plugin.name)
}

test('MSW는 개발 서버에만, Tailwind는 개발 서버와 빌드 모두에 연결된다', async () => {
  const serve = await pluginNames('serve')
  const build = await pluginNames('build')
  assert.ok(serve.some((name) => name.startsWith('msw')), `개발 서버 플러그인: ${serve.join(', ')}`)
  assert.ok(!build.some((name) => name.startsWith('msw')), `배포 빌드에 MSW가 들어갔다: ${build.join(', ')}`)
  for (const names of [serve, build]) assert.ok(names.some((name) => name.startsWith('@tailwindcss/vite')), names.join(', '))
})

test('가짜 응답이 있는 요청만 가로채고 나머지는 그대로 보낸다', async () => {
  // 테스트는 브라우저 밖이라 주소 앞부분을 '*'로 둔다(화면에서는 '/api/...'로 적어도 된다)
  const sample = [...handlers, http.get('*/api/sample', () => HttpResponse.json({ ok: true }))]
  const mocked = await getResponse(sample, new Request('http://127.0.0.1:5173/api/sample'))
  assert.deepEqual(await mocked?.json(), { ok: true })
  assert.equal(await getResponse(sample, new Request('http://127.0.0.1:5173/api/backend')), undefined)
})
