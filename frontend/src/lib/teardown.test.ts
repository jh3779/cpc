// 되돌리기 상태 조회·시작 규칙(#458)을 모의 응답으로 시험한다.
import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import type { TeardownResponse } from './serverGuardApi'
import { EMPTY_TEARDOWN_VIEW, canStartTeardown, createTeardownController, needsConsoleCheck } from './teardown.ts'

function response(patch: Partial<TeardownResponse>): TeardownResponse {
  return {
    status: 'not_started', left: [], errors: [], executed_at: null, can_teardown: true, has_app: false, mode: 'aws-start',
    ledger_pending: false, ledger_warning: null, ...patch,
  }
}

const DONE_PENDING = response({ status: 'done', ledger_pending: true, ledger_warning: 'audit_pending' })
const DONE = response({ status: 'done' })

// replies를 차례로 돌려준다(Error는 던진다). 예약된 조회는 tick()으로 직접 돌린다.
function setup(replies: (TeardownResponse | Error)[], startReply: TeardownResponse | Error = response({ status: 'running' })) {
  const calls = { get: 0, start: 0 }
  let view = EMPTY_TEARDOWN_VIEW
  let next: (() => void) | null = null
  const controller = createTeardownController({
    get: async () => {
      const reply = replies[calls.get++]
      assert.ok(reply, '예상보다 많이 조회함')
      if (reply instanceof Error) throw reply
      return reply
    },
    start: async () => {
      calls.start++
      if (startReply instanceof Error) throw startReply
      return startReply
    },
    onChange: (v) => {
      view = v
    },
    schedule: (run) => {
      next = run
      return () => {
        next = null
      }
    },
  })
  async function tick() {
    const run = next
    assert.ok(run, '예약된 조회가 없음')
    next = null
    run()
    await new Promise((resolve) => setImmediate(resolve))
  }
  return { controller, calls, tick, view: () => view, scheduled: () => next !== null }
}

describe('되돌리기 상태 조회', () => {
  it('삭제가 끝나도 기록이 남으면 경고를 두고 계속 묻다가, 복구되면 경고를 지우고 멈춘다', async () => {
    const t = setup([DONE_PENDING, DONE_PENDING, DONE])
    await t.controller.refresh()
    assert.equal(t.view().data?.ledger_warning, 'audit_pending')
    await t.tick()
    assert.equal(t.view().data?.ledger_warning, 'audit_pending')
    await t.tick()
    assert.equal(t.view().data?.ledger_warning, null)
    assert.equal(t.scheduled(), false)
    assert.equal(t.calls.start, 0)
  })

  it('대조 필요는 경고를 두고 조회를 멈춘다. 다시 지우는 동안에는 묻는다', async () => {
    const unchecked = response({ status: 'failed', ledger_pending: true, ledger_warning: 'reconcile_required' })
    const running = response({ status: 'running', ledger_pending: true, ledger_warning: 'reconcile_required' })
    const after = response({ status: 'done', ledger_pending: true, ledger_warning: 'reconcile_required' })
    const t = setup([unchecked, after], running)
    await t.controller.refresh()
    assert.equal(t.scheduled(), false)
    await t.controller.requestTeardown()
    await t.tick()
    assert.equal(t.view().data?.ledger_warning, 'reconcile_required')
    assert.equal(t.scheduled(), false)
  })

  it('조회가 한 번 실패해도 앞 상태를 두고 다시 묻는다', async () => {
    const t = setup([DONE_PENDING, new Error('끊김'), DONE])
    await t.controller.refresh()
    await t.tick()
    assert.equal(t.view().data?.ledger_warning, 'audit_pending')
    assert.ok(t.view().loadError)
    await t.tick()
    assert.equal(t.view().loadError, null)
    assert.equal(t.scheduled(), false)
  })

  it('ledger_pending이 없는 옛 서버는 도는 중일 때만 묻는다', async () => {
    const t = setup([response({ status: 'done', ledger_pending: undefined, ledger_warning: undefined })])
    await t.controller.refresh()
    assert.equal(t.scheduled(), false)
  })
})

describe('되돌리기 요청', () => {
  it('연달아 눌러도 삭제 요청은 한 번이고, 끝난 뒤에는 보내지 않는다', async () => {
    const t = setup([response({}), DONE_PENDING, DONE])
    await t.controller.refresh()
    await Promise.all([t.controller.requestTeardown(), t.controller.requestTeardown()])
    await t.controller.requestTeardown()
    await t.tick()
    await t.controller.requestTeardown()
    await t.tick()
    await t.controller.requestTeardown()
    assert.equal(t.calls.start, 1)
    assert.equal(t.scheduled(), false)
  })

  it('요청이 실패하면 다시 보내지 않고 상태만 확인한다', async () => {
    const t = setup([response({}), response({ status: 'running' })], new Error('응답 없음'))
    await t.controller.refresh()
    await t.controller.requestTeardown()
    assert.equal(t.calls.start, 1)
    assert.ok(t.view().startError)
    assert.equal(t.view().data?.status, 'running')
    assert.equal(t.scheduled(), true)
  })
})

describe('다시 지우기 조건', () => {
  it('지우는 중·모두 지움·배포 전에는 지울 수 없고, 일부 남음·실패는 다시 지울 수 있다', () => {
    assert.equal(canStartTeardown(response({ status: 'running' })), false)
    assert.equal(canStartTeardown(response({ status: 'done' })), false)
    assert.equal(canStartTeardown(response({ can_teardown: false })), false)
    assert.equal(canStartTeardown(response({ status: 'left' })), true)
    assert.equal(canStartTeardown(response({ status: 'failed' })), true)
  })

  it('실패 + 대조 필요일 때만 콘솔 확인을 받는다', () => {
    assert.equal(needsConsoleCheck(response({ status: 'failed', ledger_warning: 'reconcile_required' })), true)
    assert.equal(needsConsoleCheck(response({ status: 'done', ledger_warning: 'reconcile_required' })), false)
    assert.equal(needsConsoleCheck(response({ status: 'failed' })), false)
  })
})
