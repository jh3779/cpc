import { useState } from 'react'
import DeployPage from './DeployPage'
import { MOCK_APPROVAL_REQUEST, MOCK_DEPLOY_OVERVIEW } from './deploy.mock'
import { mapApiToApprovalRequest, mapApiToDeployOverview } from './mapApiToDeployData'
import { analyzeProject, prepareDesign } from '../../../lib/serverGuardApi'
import { ApiError } from '../../../lib/apiClient'
import type { ApprovalRequestData, DeployOverviewData } from '../../../types/deploy'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import type { DesignResult } from '../../../types/designResult'
import type { DeployRecord } from '../../../lib/stepGuard'
import './DeployPageContainer.css'

const PURPOSE = '외부 프로젝트 적용 시험'

// DeployPage는 그릴 데이터만 받는 화면이고, 서버에서 실제 데이터를 받아오는 일은 이 컨테이너가 한다.
// DesignPageContainer와 같은 패턴: 분석할 폴더가 없으면 평소처럼 mock으로 보인다.
// `design`이 있으면(설계 화면에서 이어받음) 다시 분석하지 않고 그 계획을 그대로 보여 주고 승인한다. 이 화면에서 따로 분석하면
// 승인 대상은 여전히 이어받은 계획이고, 지문이 다르면 승인을 막는다(mapApiToApprovalRequest의 digestMismatch).
export default function DeployPageContainer({
  design,
  preparing = false,
  onNavigate,
  onDeployResult,
  deployResult,
}: {
  design?: DesignResult
  preparing?: boolean // 새 계획을 준비하는 중(분석·설계 준비 응답 대기) — 그동안은 어떤 계획도 승인하지 않는다
  onNavigate?: (step: StepKey) => void
  onDeployResult?: (result: DeployRecord) => void
  deployResult?: DeployRecord // 앱이 기억하는 승인 결과(같은 계획일 때만 DeployPage가 복원한다)
}) {
  const inherited = design ? { planId: design.planId, digest: design.digest } : undefined
  const [folder, setFolder] = useState('')
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const [errorMessage, setErrorMessage] = useState('')
  const [overviewData, setOverviewData] = useState<DeployOverviewData>(() => (design ? mapApiToDeployOverview(design.analyzed, design.prepared) : MOCK_DEPLOY_OVERVIEW))
  const [approvalData, setApprovalData] = useState<ApprovalRequestData>(() => (design ? mapApiToApprovalRequest(design.prepared, inherited) : MOCK_APPROVAL_REQUEST))

  async function handleAnalyze() {
    if (!folder.trim()) return
    setStatus('loading')
    setErrorMessage('')
    try {
      const analyzed = await analyzeProject(folder.trim())
      const prepared = await prepareDesign(analyzed.profile, analyzed.design_text, 'owner', PURPOSE)
      setOverviewData(mapApiToDeployOverview(analyzed, prepared))
      setApprovalData(mapApiToApprovalRequest(prepared, inherited))
      setStatus('idle')
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : '알 수 없는 오류가 발생했어요.')
      setStatus('error')
    }
  }

  // 설계에서 계획을 이어받았으면(앱 안에서는 늘 그렇다 — 배포 단계는 계획이 있어야 열린다) 위쪽 분석 칸을 숨긴다.
  // 여기서 다시 분석해도 승인 대상은 이어받은 계획 그대로이고, 지문이 다르면 승인만 막힌다 — 새로 분석하려면 시작·설계 화면에서 한다.
  // 이어받은 계획이 없을 때(화면 단독 미리보기)만 이 칸으로 분석해 본다.
  const showAnalyzeBar = !inherited

  return (
    <>
      {showAnalyzeBar && (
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
          {status !== 'loading' && !folder.trim() && <span className="ps-deploy-server-hint">경로를 입력하면 켜져요</span>}
          {status === 'error' && <span className="ps-deploy-server-error">{errorMessage}</span>}
        </div>
      )}
      <DeployPage
        overviewData={overviewData}
        approvalData={approvalData}
        onNavigate={onNavigate}
        onDeployResult={onDeployResult}
        previousResult={deployResult}
        approveBlockedReason={preparing ? '새 계획을 준비하고 있어요 — 준비가 끝나면 이 화면이 새 계획으로 바뀌어요.' : null}
      />
    </>
  )
}
