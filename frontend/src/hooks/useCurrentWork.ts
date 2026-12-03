import { useRef, useState } from 'react'
import { analyzeProject, prepareDesign } from '../lib/serverGuardApi'
import type { AnalyzeResponse, PrepareResponse } from '../lib/serverGuardApi'
import { ApiError } from '../lib/apiClient'
import type { DesignResult } from '../types/designResult'

export const DESIGN_PURPOSE = '외부 프로젝트 적용 시험'

export type CurrentWork = {
  status: 'idle' | 'loading' | 'error'
  analysis?: AnalyzeResponse
  prepared?: PrepareResponse
  appSource?: string // 앱 실행(R2): 설계에 넣은 공개 GitHub 저장소 주소
  error?: string
}

// 지금 다루는 프로젝트 하나(분석 → 설계 계획)를 App이 들고, 화면들은 이것을 보여 주기만 한다.
// 새 분석·지우기마다 요청 번호를 올리고, 응답이 도착했을 때 번호가 바뀌었으면 버린다 — 지운 프로젝트나 늦게 도착한
// 옛 요청의 계획이 배포 승인 대상이 되지 않게(#216 리뷰). 화면을 떠나도 요청 결과는 이 번호로만 판단한다.
export function useCurrentWork() {
  const seq = useRef(0)
  const [work, setWork] = useState<CurrentWork>({ status: 'idle' })

  function fail(n: number, err: unknown, analysis?: AnalyzeResponse) {
    if (seq.current !== n) return
    setWork({ status: 'error', analysis, error: err instanceof ApiError ? err.message : '알 수 없는 오류가 발생했어요.' })
  }

  function setAnalysis(analysis: AnalyzeResponse | undefined, appSource?: string) {
    const n = ++seq.current
    if (!analysis) {
      setWork({ status: 'idle' })
      return
    }
    setWork({ status: 'loading', analysis, appSource })
    // 앱 저장소가 GitHub로 분석한 바로 그 저장소면 분석한 커밋으로 고정한다(분석한 코드 = 승인·배포할 코드, #227 리뷰)
    const sameRepo = (a?: string | null, b?: string) =>
      Boolean(a && b) && a!.replace(/\.git$/, '').replace(/\/$/, '').toLowerCase() === b!.replace(/\.git$/, '').replace(/\/$/, '').toLowerCase()
    const appCommit = sameRepo(analysis.source_url, appSource) ? (analysis.source_commit ?? undefined) : undefined
    prepareDesign(analysis.profile, analysis.design_text, 'owner', DESIGN_PURPOSE, appSource, appCommit)
      .then((prepared) => {
        if (seq.current === n) setWork({ status: 'idle', analysis, prepared, appSource })
      })
      .catch((err) => fail(n, err, analysis))
  }

  // 같은 분석으로 앱 실행을 넣거나 빼서 설계를 새로 준비한다(계획 ID·지문이 바뀐다). 실패하면 앞 설계도 버린다.
  function setAppSource(appSource: string | undefined) {
    if (work.analysis) setAnalysis(work.analysis, appSource?.trim() || undefined)
  }

  function analyzePath(folder: string) {
    const n = ++seq.current
    setWork({ status: 'loading' })
    analyzeProject(folder)
      .then((analysis) => {
        if (seq.current === n) setAnalysis(analysis)
      })
      .catch((err) => fail(n, err))
  }

  const { analysis, prepared } = work
  const design: DesignResult | undefined =
    analysis && prepared?.plan_id && prepared.digest
      ? { planId: prepared.plan_id, digest: prepared.digest, analyzed: analysis, prepared }
      : undefined
  return { work, design, setAnalysis, analyzePath, setAppSource }
}
