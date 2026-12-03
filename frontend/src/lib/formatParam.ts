// 계획의 실행 인자를 사람이 읽는 한 줄로. 객체(앱 실행 정보 등)는 [object Object]로 보이지 않게 풀어 쓴다.
export function formatParam(key: string, value: unknown): string {
  if (key === 'app' && value && typeof value === 'object') {
    const app = value as { source?: string; runtime?: string; workdir?: string; entry?: string; port?: number; commit?: string; install?: string }
    const path = [app.workdir, app.entry].filter(Boolean).join('/')
    const commit = app.commit ? ` · 커밋 ${app.commit.slice(0, 7)}` : ''
    const install = app.install === 'npm-ci' ? ' · 의존성 npm ci(잠금 파일)' : app.install === 'pip-hashes' ? ' · 의존성 pip(해시 고정)' : ''
    return `앱 실행: ${app.source ?? '?'}${commit} · ${app.runtime ?? '?'} ${path}${app.port ? ` · 포트 ${app.port}` : ''}${install}`
  }
  if (value && typeof value === 'object') return `${key}=${JSON.stringify(value)}`
  return `${key}=${String(value)}`
}
