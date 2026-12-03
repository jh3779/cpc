import { useState } from 'react'
import OpsPage from './OpsPage'
import { MOCK_OPS_OVERVIEW } from './ops.mock'
import { mapApiToOpsOverview } from './mapApiToOpsData'
import { fetchOpsStatus, OpsActionError } from './opsActions'
import { analyzeProject, prepareDesign } from '../../lib/serverGuardApi'
import { ApiError } from '../../lib/apiClient'
import type { OpsOverviewData } from '../../types/ops'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import './OpsPageContainer.css'

const PURPOSE = '외부 프로젝트 적용 시험'

// OpsPage는 그릴 데이터만 받는 화면이고, 서버에서 실제 데이터를 받아오는 일은 이 컨테이너가 한다.
// DeployPageContainer와 같은 패턴: 분석할 폴더가 없으면 평소처럼 mock으로 보인다.
// `planId`가 있으면(설계 화면에서 이어받음) 상태 조회는 그 plan_id로 한다 — App.tsx의 onPlanIdReady 참고.
export default function OpsPageContainer({
  planId,
  onNavigate,
}: {
  planId?: string
  onNavigate?: (step: StepKey) => void
}) {
  const [folder, setFolder] = useState('')
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const [errorMessage, setErrorMessage] = useState('')
  const [opsData, setOpsData] = useState<OpsOverviewData>(MOCK_OPS_OVERVIEW)

  async function handleAnalyze() {
    if (!folder.trim()) return
    setStatus('loading')
    setErrorMessage('')
    try {
      const analyzed = await analyzeProject(folder.trim())
      const prepared = await prepareDesign(analyzed.profile, analyzed.design_text, 'owner', PURPOSE)
      const opsStatus = await fetchOpsStatus(planId ?? prepared.plan_id ?? '')
      setOpsData(mapApiToOpsOverview(analyzed, prepared, opsStatus))
      setStatus('idle')
    } catch (err) {
      const message =
        err instanceof OpsActionError || err instanceof ApiError ? err.message : '알 수 없는 오류가 발생했어요.'
      setErrorMessage(message)
      setStatus('error')
    }
  }

  return (
    <>
      <div className="ps-ops-server-bar">
        <input
          className="ps-ops-server-input"
          placeholder="/Users/이름/projects/my-app (서버에서 분석할 폴더)"
          value={folder}
          onChange={(event) => setFolder(event.target.value)}
        />
        <button
          type="button"
          className="ps-ops-server-button"
          disabled={!folder.trim() || status === 'loading'}
          onClick={handleAnalyze}
        >
          {status === 'loading' ? '분석 중…' : '서버에 분석 요청'}
        </button>
        {status === 'error' && <span className="ps-ops-server-error">{errorMessage}</span>}
      </div>
      <OpsPage data={opsData} onNavigate={onNavigate} />
    </>
  )
}
