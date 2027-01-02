import { useEffect, useState } from 'react'
import { analyzeGithubRepo, AnalyzeError } from '../../api/analyze'
import { createRepoAnalysis } from './repoAnalysis'
import type { AnalysisState } from './repoAnalysis'

// 서버가 준 이유는 그대로, 응답을 읽다가 난 오류는 읽을 수 있는 문장으로 바꾼다.
async function analyze(repo: string, signal: AbortSignal) {
  try {
    return await analyzeGithubRepo(repo, signal)
  } catch (error) {
    throw error instanceof AnalyzeError ? error : new Error('분석 결과를 읽지 못했어요.', { cause: error })
  }
}

// 고른 저장소의 분석 상태. 화면을 떠나면 읽던 요청을 끊는다.
export function useAnalyze() {
  const [state, setState] = useState<AnalysisState>({ status: 'idle' })
  const [{ start, cancel }] = useState(() => createRepoAnalysis(analyze, setState))
  useEffect(() => cancel, [cancel])
  return { state, start, cancel }
}

export type Analyze = ReturnType<typeof useAnalyze>
