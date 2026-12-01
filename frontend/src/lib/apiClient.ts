// server_guard 백엔드(`code/server_guard/src/server_guard/api.py`, FastAPI)에 붙는 공통 fetch 래퍼.
// 백엔드가 127.0.0.1에서만 열리는 로컬 전용 도구이므로 기본 주소도 로컬을 가리킨다.
const BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? 'http://127.0.0.1:8000'

export class ApiError extends Error {
  status: number
  code: string

  constructor(status: number, message: string) {
    super(message)
    this.status = status
    this.code = `http_${status}`
  }
}

export async function apiPost<TResponse>(path: string, body: unknown): Promise<TResponse> {
  let res: Response
  try {
    res = await fetch(`${BASE_URL}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, '서버에 연결할 수 없어요. 백엔드(uvicorn)가 실행 중인지 확인해 주세요.')
  }
  if (!res.ok) {
    const detail = await res.json().catch(() => null)
    throw new ApiError(res.status, detail?.detail ?? `요청이 실패했어요 (${res.status}).`)
  }
  return (await res.json()) as TResponse
}

export async function apiGet<TResponse>(path: string): Promise<TResponse> {
  let res: Response
  try {
    res = await fetch(`${BASE_URL}${path}`)
  } catch {
    throw new ApiError(0, '서버에 연결할 수 없어요. 백엔드(uvicorn)가 실행 중인지 확인해 주세요.')
  }
  if (!res.ok) throw new ApiError(res.status, `요청이 실패했어요 (${res.status}).`)
  return (await res.json()) as TResponse
}
