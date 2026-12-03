// 04 운영 화면의 조치 영역(D-089). 대상은 서버(`GET /api/ops/:planId/actions`)가 정한 것만 그린다 — 화면은 대상을 계산하지 않는다.
// 모의(mock) 모드는 서버 조치가 없으므로 화면 이동만 보인다.
import { useEffect, useState } from 'react'
import { fetchOpsActions, OpsApiError } from '../../api/ops'
import { useBackendMode } from '../../hooks/useBackendMode'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import type { OpsActionsData, OpsTarget } from '../../types/opsActions'
import './OpsActionPanel.css'

type OpsActionPanelProps = {
  planId?: string
  onNavigate?: (step: StepKey) => void
  refreshKey?: string // 운영 현황을 다시 조회하면 대상도 다시 받는다
}

// 어느 조회에 대한 결과인지 함께 둔다 — 지금 키와 다르면 아직 불러오는 중이다(효과 안에서 「불러오는 중」을 따로 세우지 않는다).
type Loaded = { key: string } & ({ ok: true; data: OpsActionsData } | { ok: false; message: string })

function TargetList({ targets, empty }: { targets: OpsTarget[]; empty: string }) {
  if (targets.length === 0) return <p className="ps-ops-actions-empty">{empty}</p>
  return (
    <ul className="ps-ops-actions-list">
      {targets.map((target) => (
        <li key={target.id}>{target.name}</li>
      ))}
    </ul>
  )
}

export default function OpsActionPanel({ planId, onNavigate, refreshKey }: OpsActionPanelProps) {
  const backend = useBackendMode()
  const isLive = backend.mode === 'engine' || backend.mode === 'aws'
  const requestKey = `${planId ?? ''}|${refreshKey ?? ''}`
  const [loaded, setLoaded] = useState<Loaded | null>(null)

  useEffect(() => {
    if (!isLive) return
    let current = true // 화면을 떠났거나 더 새 조회가 시작되면 늦게 온 응답을 버린다
    fetchOpsActions(planId)
      .then((data) => current && setLoaded({ key: requestKey, ok: true, data }))
      .catch((err: unknown) =>
        current &&
        setLoaded({ key: requestKey, ok: false, message: err instanceof OpsApiError ? err.message : '알 수 없는 오류가 발생했어요.' }),
      )
    return () => {
      current = false
    }
  }, [isLive, planId, requestKey])

  const latest = loaded?.key === requestKey ? loaded : null
  const data = latest?.ok ? latest.data : null

  return (
    <section className="ps-ops-actions">
      <h2 className="ps-ops-actions-title">정리 검토</h2>
      {isLive ? (
        <>
          {latest === null && <p className="ps-ops-actions-note">대상을 불러오는 중…</p>}
          {latest?.ok === false && <p className="ps-ops-actions-error">{latest.message}</p>}
          {data && (
            <>
              <p className="ps-ops-actions-note">정리 화면과 같은 규칙으로 고른 정리 후보예요. 실행은 정리 화면에서 백업·승인을 거쳐요.</p>
              <TargetList targets={data.cleanupCandidates} empty="지금은 정리 후보가 없어요." />
              {data.expiryNotProposed.length > 0 && (
                <>
                  <p className="ps-ops-actions-note">
                    만료(임박) 표시가 있지만 정리 후보에는 없는 자원이에요. 정리는 만료일을 기준으로 고르지 않아서, 정리 화면에 나오지 않을 수 있어요.
                  </p>
                  <TargetList targets={data.expiryNotProposed} empty="" />
                </>
              )}
            </>
          )}
        </>
      ) : (
        <p className="ps-ops-actions-note">모의 모드에서는 대상 목록 없이 화면만 옮겨요(서버 조치 없음).</p>
      )}
      <button type="button" className="ps-ops-actions-button" disabled={!onNavigate} onClick={() => onNavigate?.('cleanup')}>
        정리 검토로 이동
      </button>
    </section>
  )
}
