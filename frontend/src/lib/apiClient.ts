// server_guard 백엔드(`code/server_guard/src/server_guard/api.py`, FastAPI)에 붙는 공통 fetch 래퍼.
// 기본은 같은 출처(`/api`): 개발 때는 Vite 프록시가 127.0.0.1:8000으로 넘기고, 배포 때는 같은 주소의 /api가 서버다.
// 같은 출처여야 로그인 쿠키가 붙는다(vite.config.ts). 다른 주소를 쓰려면 VITE_API_BASE_URL을 준다(로그인을 켠 서버에서는 쓰지 않는다).
const BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? ''

// 링크(<a href>)로 여는 서버 주소 — fetch와 같은 기준 주소를 붙인다(내려받기처럼 브라우저가 직접 여는 경우).
export function apiUrl(path: string): string {
  return `${BASE_URL}${path}`
}

export class ApiError extends Error {
  status: number
  code: string

  constructor(status: number, message: string) {
    super(message)
    this.status = status
    this.code = `http_${status}`
  }
}

// FastAPI 라우트가 아예 없을 때의 기본 404는 "Not Found"(영어 원문)를 그대로 돌려준다 — POST는 404를 늘
// "이 기능은 아직 서버에 없다"로 보여 주고, GET은 아래 errorFrom이 서버의 한국어 사유가 있으면 그것을 쓴다.
const NOT_WIRED_YET_MESSAGE = '아직 서버에 연결되지 않았어요(해당 기능이 아직 없어요).'

// 실패 응답을 화면 문장으로 바꾼다. 서버가 한국어 사유(`detail`)를 주면 그대로 쓰고, 라우트가 없을 때의 기본 404("Not Found")만
// 「아직 연결되지 않음」으로 바꾼다 — GitHub 목록처럼 일부러 404(계정·저장소 없음)를 주는 경로가 생겼기 때문이다.
async function errorFrom(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => null)
  const detail = typeof body?.detail === 'string' ? body.detail : null
  if (res.status === 404 && (detail === null || detail === 'Not Found')) return new ApiError(404, NOT_WIRED_YET_MESSAGE)
  return new ApiError(res.status, detail ?? `요청이 실패했어요 (${res.status}).`)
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
    if (res.status === 404) throw new ApiError(404, NOT_WIRED_YET_MESSAGE)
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
  if (!res.ok) {
    throw await errorFrom(res)
  }
  return (await res.json()) as TResponse
}
