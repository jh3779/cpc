import type { ReactNode } from 'react'
import type { Analyze } from '../useAnalyze'

const TONES = {
  busy: 'bg-primary-soft text-primary-ink',
  ok: 'bg-ok text-ok-ink',
  warn: 'bg-warn text-warn-ink',
  danger: 'bg-danger text-danger-ink',
}

function Notice({ tone, role, children }: { tone: keyof typeof TONES; role: 'status' | 'alert'; children: ReactNode }) {
  return (
    <div role={role} className={`mt-3 rounded-[10px] px-3.5 py-3 text-caption leading-[1.7] wrap-anywhere ${TONES[tone]}`}>
      {children}
    </div>
  )
}

function ActionButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} className="mt-2 rounded-control border border-line bg-surface px-3.5 py-2.5 hover:bg-primary-soft">
      {children}
    </button>
  )
}

// 저장소 분석이 어디까지 됐는지 한 자리에서 보여 준다.
function AnalysisCard({ state, start, cancel }: Analyze) {
  if (state.status === 'idle') return null

  if (state.status === 'busy') {
    return (
      <>
        <Notice tone="busy" role="status">
          <b>코드를 읽고 있어요…</b>
        </Notice>
        <ActionButton onClick={cancel}>취소</ActionButton>
      </>
    )
  }

  const again = <ActionButton onClick={() => void start(state.repo)}>다시 분석</ActionButton>

  if (state.status === 'failed') {
    return (
      <>
        <Notice tone="danger" role="alert">
          <b>분석하지 못했어요.</b>
          <br />
          {state.reason}
        </Notice>
        {again}
      </>
    )
  }

  if (state.result.profile.kind === 'unknown') {
    return (
      <>
        <Notice tone="warn" role="alert">
          <b>앱 종류를 알아보지 못했어요.</b>
          <br />
          저장소 맨 위에 앱 파일이 있는지 확인하거나 다른 저장소를 골라 주세요.
        </Notice>
        {again}
      </>
    )
  }

  const commit = state.result.raw.source_commit // 비공개 저장소는 서버가 커밋을 주지 않는다
  return (
    <Notice tone="ok" role="status">
      <b>코드를 읽었어요.</b>
      {commit && (
        <>
          {' '}
          기본 브랜치의 커밋 <code>{commit.slice(0, 7)}</code>
        </>
      )}
      <br />
      무엇을 찾았는지는 설계서에서 근거와 함께 보여요.
    </Notice>
  )
}

export default AnalysisCard
