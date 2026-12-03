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
}

export class AnalyzeError extends Error {}

async function parseAnalyzeResponse(res: Response): Promise<AnalyzeResult> {
  const body = await res.json().catch(() => null)
  if (!res.ok) {
    const detail = typeof body?.detail === 'string' ? body.detail : '분석에 실패했어요.'
    throw new AnalyzeError(detail)
  }
  return {
    profile: body.profile as AnalyzeProfile,
    design: JSON.parse(body.design_text) as SuggestedDesign,
  }
}

export async function analyzeFolder(folder: string): Promise<AnalyzeResult> {
  let res: Response
  try {
    res = await fetch(`${API_BASE_URL}/api/analyze`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder }),
    })
  } catch {
    throw new AnalyzeError('서버에 연결하지 못했어요. 로컬 API 서버가 실행 중인지 확인해 주세요.')
  }
  return parseAnalyzeResponse(res)
}

// 폴더를 드래그&드롭으로 받을 때 쓴다. 브라우저가 드롭한 폴더의 실제 경로를 주지 않으므로
// (`readDroppedFolder`), 경로 문자열 대신 파일 내용을 올려서 서버가 임시 폴더로 분석하게 한다.
export async function analyzeUploadedFiles(files: { file: File; relativePath: string }[]): Promise<AnalyzeResult> {
  const formData = new FormData()
  for (const { file, relativePath } of files) formData.append('files', file, relativePath)

  let res: Response
  try {
    res = await fetch(`${API_BASE_URL}/api/analyze/upload`, { method: 'POST', body: formData })
  } catch {
    throw new AnalyzeError('서버에 연결하지 못했어요. 로컬 API 서버가 실행 중인지 확인해 주세요.')
  }
  return parseAnalyzeResponse(res)
}
