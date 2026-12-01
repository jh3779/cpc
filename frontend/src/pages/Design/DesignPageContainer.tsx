import { useState } from 'react'
import DesignPage from './DesignPage'
import { MOCK_DESIGN_DOCUMENT } from './designDocument.mock'
import { mapApiToDesignDocument } from './mapApiToDesignDocument'
import { analyzeProject, prepareDesign } from '../../lib/serverGuardApi'
import { ApiError } from '../../lib/apiClient'
import type { DesignDocumentData } from '../../types/designDocument'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import './DesignPageContainer.css'

const PURPOSE = '외부 프로젝트 적용 시험'

// DesignPage는 그릴 데이터만 받는 화면이고(데모·시험 모두에 그대로 쓸 수 있게), 서버에서 실제 데이터를
// 받아오는 일은 이 컨테이너가 한다. 분석할 폴더가 없으면 평소처럼 mock으로 보인다.
// 서버가 실제 plan_id·지문을 돌려주면 `onPlanIdReady`로 App.tsx에 올려서, 배포·운영·정리 화면도
// 같은 plan_id·지문을 이어받게 한다(안 받으면 각 화면이 자기 mock 값을 그대로 쓴다).
export default function DesignPageContainer({
  onNavigate,
  onPlanIdReady,
}: {
  onNavigate?: (step: StepKey) => void
  onPlanIdReady?: (planId: string, digest: string) => void
}) {
  const [folder, setFolder] = useState('')
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const [errorMessage, setErrorMessage] = useState('')
  const [data, setData] = useState<DesignDocumentData>(MOCK_DESIGN_DOCUMENT)
  const [isExample, setIsExample] = useState(true)

  async function handleAnalyze() {
    if (!folder.trim()) return
    setStatus('loading')
    setErrorMessage('')
    try {
      const analyzed = await analyzeProject(folder.trim())
      const prepared = await prepareDesign(analyzed.profile, analyzed.design_text, 'owner', PURPOSE)
      setData(mapApiToDesignDocument(analyzed, prepared, PURPOSE))
      setIsExample(false)
      if (prepared.plan_id && prepared.digest) onPlanIdReady?.(prepared.plan_id, prepared.digest)
      setStatus('idle')
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : '알 수 없는 오류가 발생했어요.')
      setStatus('error')
    }
  }

  return (
    <>
      <div className="ps-design-server-bar">
        <input
          className="ps-design-server-input"
          placeholder="/Users/이름/projects/my-app (서버에서 분석할 폴더)"
          value={folder}
          onChange={(event) => setFolder(event.target.value)}
        />
        <button
          type="button"
          className="ps-design-server-button"
          disabled={!folder.trim() || status === 'loading'}
          onClick={handleAnalyze}
        >
          {status === 'loading' ? '분석 중…' : '서버에 분석 요청'}
        </button>
        {status === 'error' && <span className="ps-design-server-error">{errorMessage}</span>}
      </div>
      <DesignPage data={data} isExample={isExample} onNavigate={onNavigate} />
    </>
  )
}
