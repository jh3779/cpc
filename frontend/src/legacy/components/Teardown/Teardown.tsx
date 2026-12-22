import { useEffect, useState } from 'react'
import { ApiError } from '../../../lib/apiClient'
import { checkApp, getTeardown, startTeardown } from '../../../lib/serverGuardApi'
import type { AppCheckResponse, TeardownResponse } from '../../../lib/serverGuardApi'
import { freshBackendGuard, useBackendMode } from '../../../hooks/useBackendMode'
import MfaCodeInput from '../MfaCodeInput/MfaCodeInput'
import { MFA_CODE_PATTERN } from '../../../lib/mfaCode'
import './Teardown.css'

const CLEANUP_WITHIN_MINUTES = 60 // D-091: 만든 뒤 1시간 안에 정리
const STATUS_KO: Record<TeardownResponse['status'], string> = {
  not_started: '아직 되돌리지 않았어요',
  running: '되돌리는 중이에요(서버 종료를 기다려요, 몇 분 걸려요)',
  done: '이번 배포가 만든 자원을 모두 지웠어요',
  left: '지우지 못한 자원이 남았어요 — 콘솔에서 확인해 주세요',
  failed: '되돌리지 못했어요 — 무엇이 남았는지 확인하지 못했어요. 콘솔에서 확인해 주세요',
}

// 배포 승인 뒤: 이번 배포가 만든 자원만(이 계획 ID 태그) 지운다. 실제 배포 모드에서는 정리 기한(만든 뒤 1시간)을 보여 준다.
export default function Teardown({ planId }: { planId: string }) {
  const backend = useBackendMode()
  const [state, setState] = useState<TeardownResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [appCheck, setAppCheck] = useState<AppCheckResponse | null>(null)
  const [checking, setChecking] = useState(false)
  const [mfaCode, setMfaCode] = useState('') // 배포 세션이 끝났을 때만 받는다(보낸 뒤 비운다)

  useEffect(() => {
    let alive = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = () =>
      getTeardown(planId)
        .then((next) => {
          if (!alive) return
          setState(next)
          if (next.status === 'running') timer = setTimeout(poll, 3000)
        })
        .catch(() => undefined)
    poll()
    return () => {
      alive = false
      if (timer) clearTimeout(timer)
    }
  }, [planId, busy])

  async function onCheckApp() {
    setChecking(true)
    setError(null)
    try {
      setAppCheck(await checkApp(planId, await freshBackendGuard()))
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '앱을 확인하지 못했어요.')
    } finally {
      setChecking(false)
    }
  }

  async function onTeardown() {
    setBusy(true)
    setError(null)
    const code = askCode ? mfaCode : undefined
    setMfaCode('')
    try {
      setState(await startTeardown(planId, await freshBackendGuard(), code))
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '되돌리기를 시작하지 못했어요.')
    } finally {
      setBusy(false)
    }
  }

  const realAws = backend.mode === 'aws-start'
  const canStart = state !== null && (state.status === 'not_started' || state.status === 'failed')
  // 배포 세션이 끝났으면 화면에서 MFA 코드를 받는다(서버가 화면 입력을 받을 때만 — 아니면 서버 터미널이 묻는다)
  const askCode = realAws && backend.mfaOnScreen && state?.mfa_needed === true && canStart
  // 입력칸이 사라지면(세션이 살아남·지우기 시작·모드 바뀜) 남은 코드를 버린다 — 렌더 중 조정(effect 아님)
  const [seenAskCode, setSeenAskCode] = useState(askCode)
  if (seenAskCode !== askCode) {
    setSeenAskCode(askCode)
    if (!askCode) setMfaCode('')
  }
  if (!state || !state.can_teardown) return null
  const deadline = state.executed_at ? new Date(new Date(state.executed_at).getTime() + CLEANUP_WITHIN_MINUTES * 60_000) : null
  const autoAt = state.auto_teardown_at ? new Date(state.auto_teardown_at) : null
  const shown = autoAt ?? deadline
  return (
    <div className="ps-teardown">
      <p className="ps-teardown-title">이번 배포{state.has_app ? ' · 앱 확인과' : ''} 되돌리기</p>
      {/* 시각은 하나만: CPC가 지우기를 시도하는 시각(만든 뒤 50분)이 있으면 그것, 없으면 D-091 정리 기한(실행 뒤 1시간) — 둘을 함께 보여 10분 차이로 헷갈렸다 */}
      {realAws && shown && state.status !== 'done' && (
        <p className="ps-teardown-deadline">
          정리 기한 {shown.toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit' })}까지 —{' '}
          {autoAt ? '직접 지우지 않아도 CPC를 켜 두면 이때 지우기를 시도해요(CPC를 껐다면 다시 켜고 MFA 코드를 넣어야 이어져요). ' : ''}실제 AWS 요금이 나가고 있어요.
        </p>
      )}
      {state.has_app && state.status === 'not_started' && (
        <div className="ps-teardown-app">
          <button type="button" className="ps-teardown-secondary" disabled={checking} onClick={onCheckApp}>
            {checking ? '확인 중…' : '앱 응답 확인'}
          </button>
          {appCheck && <p className="ps-teardown-note">{appCheck.message}</p>}
        </div>
      )}
      <p className="ps-teardown-status">
        {STATUS_KO[state.status]}
        {state.auto && state.status !== 'not_started' ? ' · 정리 기한이 되어 서버가 지웠어요' : ''}
      </p>
      {state.left.length > 0 && <p className="ps-teardown-note">남은 자원: {state.left.join(', ')}</p>}
      {state.next_retry_at && state.status !== 'done' && (
        <p className="ps-teardown-note">
          CPC를 켜 두면 {new Date(state.next_retry_at).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit' })}에 다시 지우기를 시도해요(지금까지{' '}
          {state.attempts ?? 0}번 시도). CPC를 껐다면 다시 켜고 MFA 코드를 넣어야 이어져요.
        </p>
      )}
      {askCode && (
        <>
          <p className="ps-teardown-note">배포 때 만든 AWS 세션이 끝났어요 — 지우려면 MFA 코드를 다시 넣어 주세요.</p>
          <MfaCodeInput value={mfaCode} onChange={setMfaCode} disabled={busy} />
        </>
      )}
      {canStart && (
        <button type="button" className="ps-teardown-button" disabled={busy || (askCode && !MFA_CODE_PATTERN.test(mfaCode))} onClick={onTeardown}>
          {busy ? '시작하는 중…' : '이번 배포가 만든 자원 지우기'}
        </button>
      )}
      {realAws && (
        <p className="ps-teardown-note">
          {backend.mfaOnScreen
            ? '배포 때 만든 AWS 세션이 끝났으면 여기서 MFA 코드를 다시 받아요(CPC가 스스로 지우기를 시도할 때는 CPC를 띄운 터미널이 물어요).'
            : '배포 때 만든 AWS 세션이 끝났다면 서버를 띄운 터미널에서 MFA 코드를 다시 물어요.'}{' '}
          만든 서버(EC2)는 켜진 뒤 50분에 스스로 꺼지고 종료되도록 예약해 둬요 — 접속용 자원(보안 그룹·역할·프로파일)은 CPC가 지워야 해요.
        </p>
      )}
      {error && <p className="ps-teardown-error">{error}</p>}
    </div>
  )
}
