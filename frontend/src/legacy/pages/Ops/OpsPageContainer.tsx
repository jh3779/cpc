import { useState } from 'react'
import OpsPage from './OpsPage'
import OpsActionPanel from './OpsActionPanel'
import { fetchOpsStatus, OpsActionError } from './opsActions'
import { mapOpsStatusToOverview } from './mapApiToOpsData'
import type { OpsAwsStartCopy } from './mapApiToOpsData'
import { AWS_START_SCOPE } from '../../../lib/awsStartScope'
import { useBackendMode } from '../../../hooks/useBackendMode'
import Teardown from '../../components/Teardown/Teardown'
import type { OpsOverviewData } from '../../../types/ops'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import './OpsPageContainer.css'

// mock 모드: 지금까지의 화면 시안(모의 데이터)을 그대로 보인다.
// engine·aws 모드: 모의 데이터를 보이지 않는다 — 조회하기 전에는 비어 있고, 조회하면 서버가 읽은 값만 보인다(읽기 전용).
// awsStart: 실제 배포 모드면 조회 전에도 「외부 접속 없음」을 보인다(조회 결과가 아니라 이 모드의 고정 전제 — #251 리뷰)
function emptyOverview(label: string, awsStart?: OpsAwsStartCopy | null): OpsOverviewData {
  return {
    summaryLine: `${label} · 아직 조회하지 않았어요`,
    statusCards: [{ label: '서버 상태', value: '조회 전', note: '위의 「현재 상태 조회」를 눌러 주세요.' }],
    testAddress: awsStart ? { badgeLabel: awsStart.addressBadge, url: awsStart.addressText } : { badgeLabel: '확인 안 함', url: '조회 전' },
    attention: { received: false, countLabel: '조회 전', note: '조회하기 전에는 주의 목록이 없어요.', entries: [] },
    resources: [],
    resourceDetails: [],
    suggestion: { badgeLabel: '읽기 전용', message: '조회는 자원을 바꾸지 않아요.', actions: [] },
    footnoteLines: [],
  }
}

// 실제 배포 모드의 운영 화면 문구(lib/awsStartScope) — 매퍼는 import 없이 값만 받는다
const AWS_START_OPS_COPY: OpsAwsStartCopy = {
  addressBadge: AWS_START_SCOPE.opsAddressBadge,
  addressText: AWS_START_SCOPE.opsAddressText,
  deleteNote: AWS_START_SCOPE.opsDelete,
  expiry: AWS_START_SCOPE.opsExpiry,
  expiryLabel: AWS_START_SCOPE.opsExpiryLabel,
}

export default function OpsPageContainer({
  planId,
  onNavigate,
}: {
  planId?: string
  onNavigate?: (step: StepKey) => void
}) {
  const backend = useBackendMode()
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const [errorMessage, setErrorMessage] = useState('')
  const [live, setLive] = useState<{ key: string; data: OpsOverviewData } | null>(null)
  const isLive = backend.mode === 'engine' || backend.mode === 'aws' || backend.mode === 'aws-start'

  async function handleLoad() {
    setStatus('loading')
    setErrorMessage('')
    try {
      const response = await fetchOpsStatus(planId)
      setLive({ key: response.taken_at, data: mapOpsStatusToOverview(response, backend.mode === 'aws-start' ? AWS_START_OPS_COPY : null) })
      setStatus('idle')
    } catch (err) {
      setLive(null) // 실패하면 이전 값을 남기지 않는다(지금 상태로 읽히지 않게)
      setErrorMessage(err instanceof OpsActionError ? err.message : '알 수 없는 오류가 발생했어요.')
      setStatus('error')
    }
  }

  const actionPanel = <OpsActionPanel planId={planId} onNavigate={onNavigate} refreshKey={live?.key} />

  if (backend.mode === 'mock') return <OpsPage onNavigate={onNavigate} actionPanel={actionPanel} />

  // 조회 버튼·되돌리기 카드는 운영 화면 머리말 바로 아래(레이아웃 안)에 둔다 — 사이드바 위로 떠 보이지 않게
  const toolbar = (
    <>
      <div className="ps-ops-server-bar">
        <button type="button" className="ps-ops-server-button" disabled={!isLive || status === 'loading'} onClick={handleLoad}>
          {status === 'loading' ? '조회 중…' : '현재 상태 조회(읽기 전용)'}
        </button>
        {status === 'error' && <span className="ps-ops-server-error">{errorMessage}</span>}
      </div>
      {planId && (
        <div className="ps-ops-teardown">
          {/* 배포 화면을 떠나도 되돌릴 수 있게: 이 서버가 실행한 배포일 때만 보인다(Teardown이 스스로 숨는다) */}
          <Teardown planId={planId} />
        </div>
      )}
    </>
  )

  return (
    <OpsPage
      key={live?.key ?? 'empty'}
      data={live?.data ?? emptyOverview(backend.label, backend.mode === 'aws-start' ? AWS_START_OPS_COPY : null)}
      headerNote={backend.label}
      onNavigate={onNavigate}
      toolbar={toolbar}
      actionPanel={actionPanel}
    />
  )
}
