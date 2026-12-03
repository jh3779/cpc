import { useState } from 'react'
import DesignPage from './DesignPage'
import { MOCK_DESIGN_DOCUMENT } from './designDocument.mock'
import { mapApiToDesignDocument } from './mapApiToDesignDocument'
import { DESIGN_PURPOSE } from '../../hooks/useCurrentWork'
import type { CurrentWork } from '../../hooks/useCurrentWork'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import './DesignPageContainer.css'

// DesignPage는 그릴 데이터만 받는 화면이다. 분석·설계 요청과 그 결과는 App의 현재 작업(useCurrentWork)이 들고 있고,
// 이 컨테이너는 그것을 보여 주기만 한다 — 화면을 떠났다 돌아와도, 늦은 응답이 와도 보이는 계획과 승인할 계획이 같다.
// 분석이 없으면 평소처럼 mock으로 보인다.
export default function DesignPageContainer({
  work,
  onAnalyzePath,
  onAppSource,
  onNavigate,
}: {
  work: CurrentWork
  onAnalyzePath: (folder: string) => void
  onAppSource?: (source: string | undefined) => void
  onNavigate?: (step: StepKey) => void
}) {
  const [folder, setFolder] = useState('')
  // GitHub로 시작한 공개 저장소면 그 주소를 미리 채워 둔다 — 설계에 넣는 것은 사람이 「설계에 넣기」를 누를 때다.
  const [appInput, setAppInput] = useState(work.appSource ?? work.analysis?.source_url ?? '')
  const real = work.analysis && work.prepared ? mapApiToDesignDocument(work.analysis, work.prepared, DESIGN_PURPOSE) : null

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
          disabled={!folder.trim() || work.status === 'loading'}
          onClick={() => onAnalyzePath(folder.trim())}
        >
          {work.status === 'loading' ? '분석 중…' : '서버에 분석 요청'}
        </button>
        {work.status === 'error' && <span className="ps-design-server-error">{work.error}</span>}
      </div>
      {onAppSource && (
        <div className="ps-design-app-bar">
          <span className="ps-design-app-label">앱까지 실행(선택)</span>
          <input
            className="ps-design-server-input"
            placeholder="https://github.com/계정/저장소 — 공개 저장소, 분석한 폴더와 같은 저장소"
            value={appInput}
            onChange={(event) => setAppInput(event.target.value)}
          />
          <button
            type="button"
            className="ps-design-server-button"
            disabled={!work.analysis || !appInput.trim() || work.status === 'loading'}
            onClick={() => onAppSource(appInput.trim())}
          >
            설계에 넣기
          </button>
          {work.appSource && (
            <button type="button" className="ps-design-server-button" disabled={work.status === 'loading'} onClick={() => onAppSource(undefined)}>
              앱 실행 빼기
            </button>
          )}
        </div>
      )}
      <DesignPage data={real ?? MOCK_DESIGN_DOCUMENT} isExample={!real} onNavigate={onNavigate} />
    </>
  )
}
