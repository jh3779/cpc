import { http, HttpResponse } from 'msw'
import type { Workspace } from '../api/workspace.ts'

// 서버(code/server_guard/src/server_guard/api.py)에 **아직 없는** API만 여기에 둔다.
// 서버에 같은 경로가 생기면 handlers.test.ts가 실패한다 — 그때 이 파일에서 지우면 화면은 진짜 응답을 쓴다.
const workspace: Workspace = {
  organization: 'AI 캠퍼스 2기',
  course: '최종 프로젝트',
  team: '5팀',
  role: '교육생',
}

export const handlers = [http.get('*/api/workspace', () => HttpResponse.json(workspace))]
