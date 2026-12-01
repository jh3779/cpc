import { useState } from 'react'
import DeployPage from './DeployPage'
import { MOCK_APPROVAL_REQUEST, MOCK_DEPLOY_OVERVIEW } from './deploy.mock'
import { mapApiToApprovalRequest, mapApiToDeployOverview } from './mapApiToDeployData'
import { analyzeProject, prepareDesign } from '../../lib/serverGuardApi'
import { ApiError } from '../../lib/apiClient'
import type { ApprovalRequestData, DeployOverviewData } from '../../types/deploy'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import './DeployPageContainer.css'

const PURPOSE = '외부 프로젝트 적용 시험'

// DeployPage는 그릴 데이터만 받는 화면이고, 서버에서 실제 데이터를 받아오는 일은 이 컨테이너가 한다.
// DesignPageContainer와 같은 패턴: 분석할 폴더가 없으면 평소처럼 mock으로 보인다.
// `planId`/`digest`가 있으면(설계 화면에서 이어받음) 이 화면이 자체로 다시 분석·설계해도, 실제
// 승인 대상은 그 값으로 못박는다 — App.tsx의 onPlanIdReady 참고.
export default function DeployPageContainer({
  planId,
  digest,
  onNavigate,
}: {
  planId?: string
  digest?: string
  onNavigate?: (step: StepKey) => void
}) {
  const [folder, setFolder] = useState('')
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const [errorMessage, setErrorMessage] = useState('')
  const [overviewData, setOverviewData] = useState<DeployOverviewData>(MOCK_DEPLOY_OVERVIEW)
  const [approvalData, setApprovalData] = useState<ApprovalRequestData>(MOCK_APPROVAL_REQUEST)

  async function handleAnalyze() {
    if (!folder.trim()) return
    setStatus('loading')
    setErrorMessage('')
    try {
      const analyzed = await analyzeProject(folder.trim())
      const prepared = await prepareDesign(analyzed.profile, analyzed.design_text, 'owner', PURPOSE)
      const inherited = planId && digest ? { planId, digest } : undefined
      setOverviewData(mapApiToDeployOverview(analyzed, prepared))
      setApprovalData(mapApiToApprovalRequest(prepared, inherited))
      setStatus('idle')
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : '알 수 없는 오류가 발생했어요.')
      setStatus('error')
    }
  }

  return (
    <>
      <div className="ps-deploy-server-bar">
        <input
          className="ps-deploy-server-input"
          placeholder="/Users/이름/projects/my-app (서버에서 분석할 폴더)"
          value={folder}
          onChange={(event) => setFolder(event.target.value)}
        />
        <button
          type="button"
          className="ps-deploy-server-button"
          disabled={!folder.trim() || status === 'loading'}
          onClick={handleAnalyze}
        >
          {status === 'loading' ? '분석 중…' : '서버에 분석 요청'}
        </button>
        {status === 'error' && <span className="ps-deploy-server-error">{errorMessage}</span>}
      </div>
      <DeployPage overviewData={overviewData} approvalData={approvalData} onNavigate={onNavigate} />
    </>
  )
}
