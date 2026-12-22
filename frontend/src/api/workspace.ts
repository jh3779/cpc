import { apiGet } from '../lib/apiClient.ts'

// 로그인한 사람이 속한 기관·과정·팀. **서버에 아직 없다** — 필드는 임시 안이고 서버 담당자와 정한 뒤 맞춘다.
export type Workspace = {
  organization: string
  course: string
  team: string
  role: string
}

export function getWorkspace(): Promise<Workspace> {
  return apiGet<Workspace>('/api/workspace')
}
