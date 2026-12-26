import { useState } from 'react'
import { useBackendMode } from '../../hooks/useBackendMode'
import { useTeardown } from '../../hooks/useTeardown'
import { ApiError } from '../../lib/apiClient'
import { MFA_CODE_PATTERN, cleanMfaCode } from '../../lib/mfaCode'
import type { TeardownResponse } from '../../lib/serverGuardApi'
import { TEARDOWN_WARNING_TEXT, canStartTeardown, needsConsoleCheck } from '../../lib/teardown'

const CLEANUP_WITHIN_MINUTES = 60 // D-091: 만든 뒤 1시간 안에 정리

const TONE = {
  plain: 'bg-soft text-muted',
  busy: 'bg-primary-soft text-primary-ink',
  ok: 'bg-ok text-ok-ink',
  warn: 'bg-warn text-warn-ink',
  danger: 'bg-danger text-danger-ink',
}

const STATE: Record<TeardownResponse['status'], { title: string; chip: string; tone: keyof typeof TONE }> = {
  not_started: { title: '이번 배포로 만든 자원이 남아 있어요', chip: '지우기 전', tone: 'plain' },
  running: { title: '지우는 중이에요', chip: '지우는 중', tone: 'busy' },
  done: { title: '모두 지웠어요', chip: '모두 지움', tone: 'ok' },
  left: { title: '일부가 남았어요', chip: '일부 남음', tone: 'warn' },
  failed: { title: '지우지 못했어요', chip: '실패', tone: 'danger' },
}
const BEFORE_DEPLOY = { title: '아직 지울 것이 없어요', chip: '만들기 전', tone: 'plain' } as const
const UNCHECKED = { title: '결과를 확인하지 못했어요', chip: '대조 필요', tone: 'warn' } as const

const WARNING_TITLE: Record<NonNullable<TeardownResponse['ledger_warning']>, string> = {
  audit_pending: '지우기 기록(감사) 저장이 밀렸어요',
  note_pending: '실행 기록 저장이 밀렸어요',
  reconcile_required: '결과 대조가 필요해요',
}

const BOX = 'mt-2.5 rounded-control px-3.5 py-3 text-caption'
const BUTTON = 'mt-2.5 cursor-pointer rounded-control px-3.5 py-2.5 font-bold disabled:cursor-default disabled:opacity-45'
const DANGER_BUTTON = `${BUTTON} bg-danger-ink text-white`

function clock(value: string | number): string {
  return new Date(value).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit' })
}

function errorText(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback
}

// 이번 배포가 만든 자원 지우기. 삭제는 「지우기」를 확인까지 누른 때만 요청한다.
function TeardownCard({ planId }: { planId: string }) {
  const backend = useBackendMode()
  const { data, busy, loadError, startError, requestTeardown, refresh } = useTeardown(planId)
  const [confirming, setConfirming] = useState(false)
  const [checked, setChecked] = useState(false)
  const [mfaCode, setMfaCode] = useState('')

  const real = backend.mode === 'aws-start'
  const canStart = data !== null && canStartTeardown(data)
  const askCode = canStart && real && backend.mfaOnScreen && data.mfa_needed === true

  // 지울 수 없게 되면(지우기 시작·완료) 확인 단계·체크·입력한 코드를 버린다
  const [seenCanStart, setSeenCanStart] = useState(canStart)
  if (seenCanStart !== canStart) {
    setSeenCanStart(canStart)
    setConfirming(false)
    setChecked(false)
    setMfaCode('')
  }

  const heading = (
    <h2 className="mt-6 mb-2 font-bold">이번 배포가 만든 자원 지우기</h2>
  )

  if (!data) {
    return (
      <>
        {heading}
        <section className="rounded-panel border border-line bg-surface p-4">
          {loadError ? (
            <>
              <p role="alert">{errorText(loadError, '상태를 확인하지 못했어요.')}</p>
              <button type="button" className={`${BUTTON} border border-line`} onClick={refresh}>
                다시 확인
              </button>
            </>
          ) : (
            <p className="text-muted">확인 중…</p>
          )}
        </section>
      </>
    )
  }

  const unchecked = needsConsoleCheck(data)
  const state = !data.can_teardown ? BEFORE_DEPLOY : unchecked ? UNCHECKED : STATE[data.status]
  const warning = data.ledger_warning ?? null
  const retry = data.next_retry_at
    ? `CPC를 켜 두면 ${clock(data.next_retry_at)}에 다시 시도해요(지금까지 ${data.attempts ?? 0}번 시도). 껐다면 다시 켜고 MFA 코드를 넣어야 이어져요.`
    : null
  const deadline = data.executed_at ? Date.parse(data.executed_at) + CLEANUP_WITHIN_MINUTES * 60_000 : null
  const costShown = real && data.can_teardown && data.status !== 'done' && data.status !== 'running'
  const blocked = busy || backend.mode === null || (unchecked && !checked)

  const description = !data.can_teardown
    ? '배포를 시작하면 여기서 지울 수 있어요.'
    : data.status === 'running'
      ? '끝날 때까지 이 화면에서 상태를 확인해요.'
      : data.status === 'done'
        ? `남은 자원이 없어요.${data.auto ? ' 정리 기한이 되어 서버가 지웠어요.' : ''}`
        : real
          ? 'EC2 서버, 보안 그룹, IAM 역할·프로파일'
          : '이번 배포가 만든 자원'

  function remove() {
    const code = askCode ? mfaCode : undefined
    setMfaCode('')
    setChecked(false)
    setConfirming(false)
    requestTeardown(code)
  }

  return (
    <>
      {heading}
      <section className="rounded-panel border border-line bg-surface p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <b role="status">{state.title}</b>
          <span className={`rounded-control px-2.5 py-1 text-xs font-bold ${TONE[state.tone]}`}>{state.chip}</span>
        </div>
        <p className="mt-1 text-caption text-muted">{description}</p>

        {costShown && (
          <div className={`${BOX} bg-warn text-warn-ink`}>
            <b>실제 AWS 요금이 나가고 있어요.</b>
            {data.auto_teardown_at ? (
              <p>
                직접 지우지 않아도 CPC를 켜 두면 {clock(data.auto_teardown_at)}에 지우기를 시도해요. 껐다면 다시 켜고 MFA 코드를 넣어야 이어져요.
              </p>
            ) : (
              deadline && <p>정리 기한은 {clock(deadline)}까지예요.</p>
            )}
          </div>
        )}

        {data.status === 'left' && (
          <div role="alert" className={`${BOX} bg-warn text-warn-ink`}>
            <b>남은 자원: {data.left.join(', ')}</b>
            <p>{retry ?? '아래 버튼으로 다시 시도할 수 있어요.'}</p>
          </div>
        )}

        {data.status === 'failed' && !unchecked && (
          <div role="alert" className={`${BOX} bg-danger text-danger-ink`}>
            <b>지우지 못했어요.</b>
            <p>{real ? `자원이 남아 있으면 요금이 계속 나가요. ${retry ?? '다시 시도해 주세요.'}` : '자원이 남아 있을 수 있어요. 다시 시도해 주세요.'}</p>
          </div>
        )}

        {unchecked && retry && <p className="mt-2.5 text-caption text-muted">{retry}</p>}

        {warning && (
          <div role="status" className={`${BOX} bg-warn text-warn-ink`}>
            <b>{WARNING_TITLE[warning]}</b>
            <p>{TEARDOWN_WARNING_TEXT[warning]}</p>
          </div>
        )}

        {askCode && (
          <label className="mt-3 block text-caption font-semibold">
            MFA 6자리
            <input
              className="mt-1.5 block w-44 rounded-control border border-line px-3 py-2 tracking-[4px]"
              value={mfaCode}
              onChange={(event) => setMfaCode(cleanMfaCode(event.target.value))}
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="000000"
              disabled={busy}
            />
            <span className="mt-1 block text-xs font-normal text-muted">배포 때 만든 AWS 세션이 끝나서 다시 받아요.</span>
          </label>
        )}
        {canStart && real && !backend.mfaOnScreen && data.mfa_needed && (
          <p className="mt-3 text-caption text-muted">배포 때 만든 AWS 세션이 끝났어요. 서버를 띄운 터미널에서 MFA 코드를 물어요.</p>
        )}

        {canStart && unchecked && !confirming && (
          <label className="mt-3 flex items-start gap-2.5">
            <input type="checkbox" className="mt-0.5 size-4" checked={checked} onChange={(event) => setChecked(event.target.checked)} />
            AWS 콘솔에서 남은 자원을 확인했어요
          </label>
        )}

        {canStart && !confirming && (
          <button type="button" className={DANGER_BUTTON} disabled={blocked} onClick={() => setConfirming(true)}>
            {busy ? '시작하는 중…' : data.status === 'not_started' ? '이번 배포가 만든 자원 지우기' : '다시 지우기'}
          </button>
        )}

        {canStart && confirming && (
          <>
            <div role="alert" className={`${BOX} bg-danger text-danger-ink`}>
              <b>지우면 되돌릴 수 없어요.</b>{' '}
              {real ? '이번 배포의 서버와 접속용 자원을 지워요.' : '이번 배포가 만든 자원을 지우고, 안의 데이터도 사라져요.'}
            </div>
            <div className="flex flex-wrap gap-2">
              <button type="button" className={DANGER_BUTTON} disabled={busy || (askCode && !MFA_CODE_PATTERN.test(mfaCode))} onClick={remove}>
                지우기
              </button>
              <button type="button" className={`${BUTTON} border border-line`} onClick={() => setConfirming(false)}>
                취소
              </button>
            </div>
          </>
        )}

        {startError !== null && (
          <p role="alert" className="mt-2.5 text-caption text-danger-ink">
            {errorText(startError, '지우기를 시작하지 못했어요.')}
          </p>
        )}
        {loadError !== null && (
          <p role="status" className="mt-2.5 text-caption text-muted">
            최신 상태를 받지 못했어요. 앞에서 받은 상태를 보여 주고 있어요.
          </p>
        )}
      </section>
    </>
  )
}

export default TeardownCard
