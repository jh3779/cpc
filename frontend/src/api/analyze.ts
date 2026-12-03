import type { AnalyzeResponse, ProjectProfile } from '../lib/serverGuardApi'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '' // 같은 출처(`/api`) — lib/apiClient.ts 참고

export type ProfileKind = 'web_app' | 'function' | 'static_site' | 'unknown'

export type AnalyzeProfile = {
  project: string
  kind: ProfileKind
  runtime: string
  framework: string
  entry: string
  port: number | string
  needs: {
    db: string
    db_engine: string
    storage: string
  }
}

export type SuggestedResource = {
  kind: string
  params?: Record<string, unknown>
}

export type SuggestedDesign = {
  project: string
  ttl_days: number
  access: string
  resources: SuggestedResource[]
}

export type AnalyzeResult = {
  profile: AnalyzeProfile
  design: SuggestedDesign
  // 서버 응답 그대로(분석 근거 포함) — 설계 화면이 이 결과로 바로 설계를 준비한다(경로를 다시 입력하지 않게).
  raw: AnalyzeResponse
}

export class AnalyzeError extends Error {}

// 서버 응답(raw) → 화면용 분석 결과. 시작 화면에 다시 들어올 때 App이 들고 있는 분석을 되살리는 데도 쓴다.
export function toAnalyzeResult(raw: AnalyzeResponse): AnalyzeResult {
  return { profile: raw.profile as unknown as AnalyzeProfile, design: JSON.parse(raw.design_text) as SuggestedDesign, raw }
}

async function parseAnalyzeResponse(res: Response): Promise<AnalyzeResult> {
  const body = await res.json().catch(() => null)
  if (!res.ok) {
    const detail = typeof body?.detail === 'string' ? body.detail : '분석에 실패했어요.'
    throw new AnalyzeError(detail)
  }
  return toAnalyzeResult({
    profile: body.profile as ProjectProfile,
    design_text: body.design_text as string,
    source_url: typeof body.source_url === 'string' ? body.source_url : null,
    // 분석한 커밋 — 같은 저장소로 앱 실행을 넣으면 이 커밋으로 승인·배포한다(버리면 서버가 준비 때 다른 커밋을 고를 수 있다, #227 리뷰)
    source_commit: typeof body.source_commit === 'string' && /^[0-9a-f]{40}$/.test(body.source_commit) ? body.source_commit : null,
  })
}

// 취소된 요청(사용자가 지우기·직접 설명·새 분석을 눌렀거나 화면을 떠남)은 오류로 보이지 않게 따로 표시한다.
export class AnalyzeCancelled extends Error {}

function failed(signal?: AbortSignal): Error {
  return signal?.aborted ? new AnalyzeCancelled('취소됨') : new AnalyzeError('서버에 연결하지 못했어요. 로컬 API 서버가 실행 중인지 확인해 주세요.')
}

export async function analyzeFolder(folder: string, signal?: AbortSignal): Promise<AnalyzeResult> {
  let res: Response
  try {
    res = await fetch(`${API_BASE_URL}/api/analyze`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder }),
      signal,
    })
  } catch {
    throw failed(signal)
  }
  return parseAnalyzeResponse(res)
}

// 폴더를 드래그&드롭으로 받을 때 쓴다. 브라우저가 드롭한 폴더의 실제 경로를 주지 않으므로
// (`readDroppedFolder`), 경로 문자열 대신 파일 내용을 올려서 서버가 임시 폴더로 분석하게 한다.
export async function analyzeUploadedFiles(files: { file: File; relativePath: string }[], signal?: AbortSignal): Promise<AnalyzeResult> {
  const formData = new FormData()
  for (const { file, relativePath } of files) formData.append('files', file, relativePath)

  let res: Response
  try {
    res = await fetch(`${API_BASE_URL}/api/analyze/upload`, { method: 'POST', body: formData, signal })
  } catch {
    throw failed(signal)
  }
  return parseAnalyzeResponse(res)
}

// GitHub에서 고른 저장소(기본 브랜치)를 서버가 받아 임시 폴더에서 분석한다(D-092 초안). 공개 저장소면 응답에 주소가 온다.
export async function analyzeGithubRepo(fullName: string, signal?: AbortSignal): Promise<AnalyzeResult> {
  let res: Response
  try {
    res = await fetch(`${API_BASE_URL}/api/analyze/github`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ full_name: fullName }),
      signal,
    })
  } catch {
    throw failed(signal)
  }
  if (res.status === 404) {
    const body = await res.clone().json().catch(() => null)
    if (typeof body?.detail !== 'string' || body.detail === 'Not Found') throw new AnalyzeError('이 서버에는 아직 GitHub 분석 기능이 없어요.')
  }
  const result = await parseAnalyzeResponse(res)
  return { ...result, raw: { ...result.raw, origin: 'github' } } // 시작 화면에 다시 들어올 때 「GitHub」로 보이게
}
