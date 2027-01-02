import type { AnalyzeResult } from '../../api/analyze'

export type AnalysisState =
  | { status: 'idle' }
  | { status: 'busy'; repo: string }
  | { status: 'done'; repo: string; result: AnalyzeResult }
  | { status: 'failed'; repo: string; reason: string }

// 서버(web_github.valid_full_name)와 같은 모양만 보낸다. 최종 검사는 서버가 한다.
const REPO_NAME = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/(?!\.{1,2}$)(?!.*\.git$)[A-Za-z0-9_.-]{1,100}$/

export function isRepoName(name: string): boolean {
  return REPO_NAME.test(name)
}

// 분석은 한 번에 하나만 한다. 새로 시작하거나 취소하면 앞 요청을 끊고, 그 요청의 결과가 늦게 와도 버린다.
export function createRepoAnalysis(
  analyze: (repo: string, signal: AbortSignal) => Promise<AnalyzeResult>,
  onChange: (state: AnalysisState) => void,
) {
  let running: { repo: string; request: AbortController } | null = null

  async function start(repo: string): Promise<void> {
    if (running?.repo === repo) return // 같은 저장소를 읽는 중이면 다시 보내지 않는다
    running?.request.abort()
    const mine = { repo, request: new AbortController() }
    running = mine
    onChange({ status: 'busy', repo })

    let next: AnalysisState
    try {
      next = { status: 'done', repo, result: await analyze(repo, mine.request.signal) }
    } catch (error) {
      next = { status: 'failed', repo, reason: error instanceof Error ? error.message : '분석에 실패했어요.' }
    }
    if (running !== mine) return
    running = null
    onChange(next)
  }

  function cancel(): void {
    if (!running) return
    running.request.abort()
    running = null
    onChange({ status: 'idle' })
  }

  return { start, cancel }
}
