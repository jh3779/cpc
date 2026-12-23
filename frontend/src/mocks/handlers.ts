import type { HttpHandler } from 'msw'

// 서버에 아직 없는 API의 가짜 응답을 여기에 적는다. 서버에 생기면 지운다.
// 예: http.get('/api/projects', () => HttpResponse.json([{ name: 'study-api' }]))
export const handlers: HttpHandler[] = []
