// 배포 되돌리기의 상태 조회·시작 규칙(#458). 화면과 떼어 두어 `npm test`로 시험한다.
// 지키는 것: 삭제 요청은 사용자가 누를 때만 한 번 보낸다. 기록이 늦어도 다시 보내지 않고 조회만 이어 간다.
import type { TeardownResponse } from './serverGuardApi'

export const TEARDOWN_POLL_MS = 3000

export const TEARDOWN_WARNING_TEXT: Record<NonNullable<TeardownResponse['ledger_warning']>, string> = {
  audit_pending: '감사 기록을 저장하지 못해 기다리고 있어요. 기록을 위해 다시 지우지 않아도 돼요.',
  note_pending: '실행 기록을 저장하지 못해 기다리고 있어요. 기록을 위해 다시 지우지 않아도 돼요.',
  reconcile_required: '결과를 확인하지 못한 삭제 시도가 있어요. 콘솔과 기록을 대조해 주세요.',
}

/** 삭제가 도는 중이거나 서버가 다시 쓰는 기록이 남아 있으면 계속 묻는다.
 * 「대조 필요」는 서버가 스스로 풀지 않으므로 경고만 두고 멈춘다(#458 답변). */
export function shouldPollTeardown(data: TeardownResponse): boolean {
  return data.status === 'running' || (data.ledger_pending === true && data.ledger_warning !== 'reconcile_required')
}

export function canStartTeardown(data: TeardownResponse): boolean {
  return data.can_teardown && data.status !== 'running' && data.status !== 'done' // 일부 남음도 다시 지울 수 있다
}

/** 삭제가 실패했고 결과도 확인되지 않았다 — 콘솔을 확인했다고 체크해야 다시 지울 수 있다. */
export function needsConsoleCheck(data: TeardownResponse): boolean {
  return data.status === 'failed' && data.ledger_warning === 'reconcile_required'
}

export type TeardownView = {
  data: TeardownResponse | null
  busy: boolean // 삭제 요청을 보내는 중
  loadError: unknown // 마지막 상태 조회가 실패했다(data는 그 전 값)
  startError: unknown
}

export const EMPTY_TEARDOWN_VIEW: TeardownView = { data: null, busy: false, loadError: null, startError: null }

type Options = {
  get: () => Promise<TeardownResponse>
  start: (mfaCode?: string) => Promise<TeardownResponse>
  onChange: (view: TeardownView) => void
  schedule?: (run: () => void) => () => void // 다음 조회를 예약하고 취소 함수를 돌려준다
}

function scheduleLater(run: () => void): () => void {
  const timer = setTimeout(run, TEARDOWN_POLL_MS)
  return () => clearTimeout(timer)
}

export function createTeardownController({ get, start, onChange, schedule = scheduleLater }: Options) {
  let view = EMPTY_TEARDOWN_VIEW
  let cancel: (() => void) | null = null
  let latest = 0 // 늦게 도착한 옛 조회 응답이 새 상태를 덮지 않게
  let disposed = false

  function update(patch: Partial<TeardownView>) {
    view = { ...view, ...patch }
    onChange(view)
  }

  function stopTimer() {
    cancel?.()
    cancel = null
  }

  function plan() {
    stopTimer()
    if (view.data && shouldPollTeardown(view.data)) cancel = schedule(() => void refresh())
  }

  async function refresh(): Promise<void> {
    if (disposed || view.busy) return
    stopTimer()
    const turn = ++latest
    try {
      const data = await get()
      if (disposed || turn !== latest) return
      update({ data, loadError: null })
    } catch (err) {
      if (disposed || turn !== latest) return
      update({ loadError: err }) // 일시 장애면 아래에서 다시 조회한다
    }
    plan()
  }

  async function requestTeardown(mfaCode?: string): Promise<void> {
    if (disposed || view.busy || !view.data || !canStartTeardown(view.data)) return
    stopTimer()
    latest++
    update({ busy: true, startError: null })
    try {
      const data = await start(mfaCode)
      if (disposed) return
      update({ data, busy: false, loadError: null })
      plan()
    } catch (err) {
      if (disposed) return
      update({ busy: false, startError: err })
      await refresh() // 요청이 닿았는지 모른다 — 다시 보내지 않고 상태만 확인한다
    }
  }

  function dispose() {
    disposed = true
    stopTimer()
  }

  return { refresh, requestTeardown, dispose }
}
