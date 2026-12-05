// apiClient의 실패 응답 → 화면 문장 규칙(node --test로 돈다: `npm test`).
// 지키는 것: 라우트가 아예 없는 404(FastAPI 기본 {"detail":"Not Found"}, 또는 JSON이 아닌 404)만 「아직 연결되지 않음」으로 바꾸고,
// 서버가 일부러 보낸 404(계획 소유 확인 실패·서버가 모르는 계획·GitHub 저장소 없음 등, 한국어 detail)는 그 사유를 그대로 보인다 — POST·GET 똑같이.
import assert from 'node:assert/strict'
import { afterEach, describe, it } from 'node:test'

import { ApiError, NOT_WIRED_YET_MESSAGE, apiGet, apiPost } from './apiClient.ts'

const realFetch = globalThis.fetch

function serverReplies(status: number, body: unknown, contentType = 'application/json'): void {
  const text = typeof body === 'string' ? body : JSON.stringify(body)
  globalThis.fetch = async () => new Response(text, { status, headers: { 'Content-Type': contentType } })
}

async function failureOf(call: () => Promise<unknown>): Promise<ApiError> {
  try {
    await call()
  } catch (err) {
    assert.ok(err instanceof ApiError, `ApiError가 아님: ${String(err)}`)
    return err
  }
  assert.fail('실패해야 하는 요청이 성공했어요')
}

afterEach(() => {
  globalThis.fetch = realFetch
})

const CALLS = {
  POST: () => apiPost('/api/deploy/approval/submit', { plan_id: 'p1' }),
  GET: () => apiGet('/api/ops/status?plan_id=p1'),
}

for (const [method, call] of Object.entries(CALLS)) {
  describe(`${method} 실패 응답`, () => {
    it('라우트가 없는 404(FastAPI 기본 "Not Found")는 「아직 연결되지 않음」', async () => {
      serverReplies(404, { detail: 'Not Found' })
      const err = await failureOf(call)
      assert.equal(err.status, 404)
      assert.equal(err.message, NOT_WIRED_YET_MESSAGE)
    })

    it('JSON이 아닌 404(프록시·정적 서버의 기본 페이지)도 「아직 연결되지 않음」', async () => {
      serverReplies(404, '<html>404</html>', 'text/html')
      assert.equal((await failureOf(call)).message, NOT_WIRED_YET_MESSAGE)
    })

    // 백엔드가 일부러 보내는 404 전부(api.py `_own`·`_no_auth`, web_backend.py WebActionError(404), web_github.py RepoError(404))
    for (const detail of [
      '이 계정의 계획이 아니에요.',
      '서버가 준비한 계획이 아니에요 — 설계를 다시 준비해 주세요.',
      '이 서버는 로그인을 쓰지 않아요.',
      '저장소나 계정을 찾지 못했어요(또는 접근 권한이 없어요).',
    ]) {
      it(`서버가 사유를 보낸 404는 그 사유를 보인다: ${detail}`, async () => {
        serverReplies(404, { detail })
        const err = await failureOf(call)
        assert.equal(err.status, 404)
        assert.equal(err.message, detail)
      })
    }

    it('404가 아닌 실패는 서버 사유를 그대로 보인다(기존 동작)', async () => {
      serverReplies(409, { detail: '보류 중이에요 — 먼저 검토를 다시 열어 주세요.' })
      const err = await failureOf(call)
      assert.equal(err.status, 409)
      assert.equal(err.message, '보류 중이에요 — 먼저 검토를 다시 열어 주세요.')
    })

    it('사유가 없는 실패는 상태 코드를 담은 기본 문장(기존 동작)', async () => {
      serverReplies(500, 'Internal Server Error', 'text/plain')
      const err = await failureOf(call)
      assert.equal(err.status, 500)
      assert.equal(err.message, '요청이 실패했어요 (500).')
    })

    it('문장이 아닌 detail(422 검증 오류 목록)은 기본 문장으로 — 목록을 문자열로 찍지 않는다', async () => {
      serverReplies(422, { detail: [{ type: 'missing', loc: ['body', 'plan_id'], msg: 'Field required' }] })
      const err = await failureOf(call)
      assert.equal(err.status, 422)
      assert.equal(err.message, '요청이 실패했어요 (422).')
    })

    it('서버에 닿지 못하면 status 0과 연결 안내', async () => {
      globalThis.fetch = async () => {
        throw new TypeError('fetch failed')
      }
      const err = await failureOf(call)
      assert.equal(err.status, 0)
      assert.match(err.message, /서버에 연결할 수 없어요/)
    })
  })
}
