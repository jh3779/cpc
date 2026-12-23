import { useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { listGithubRepos } from '../../../lib/serverGuardApi'
import type { GithubRepo } from '../../../lib/serverGuardApi'
import { ApiError } from '../../../lib/apiClient'
import { useAuth } from '../../context/authContext'
import './GithubPicker.css'

// 서버(web_github.valid_full_name)와 같은 모양만 보낸다 — 최종 검사는 서버가 한다.
const FULL_NAME = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/

// GitHub 저장소 고르기(D-092 초안). 로그인했으면 내 저장소(비공개 포함)를 바로 불러오고,
// 로그인을 쓰지 않는 로컬 서버면 계정 이름으로 공개 저장소를 불러온다. 고른 저장소는 서버가 받아 분석한다.
export default function GithubPicker({
  busy,
  error,
  onPick,
}: {
  busy: boolean
  error: string | null
  onPick: (fullName: string) => void
}) {
  const { user } = useAuth()
  const [account, setAccount] = useState('')
  const [repos, setRepos] = useState<GithubRepo[] | null>(null)
  const [signedIn, setSignedIn] = useState(false)
  const [loading, setLoading] = useState(Boolean(user))
  const [loadError, setLoadError] = useState<string | null>(null)
  const [filter, setFilter] = useState('')
  const [selected, setSelected] = useState<string | null>(null)
  const [truncated, setTruncated] = useState(false)
  const [direct, setDirect] = useState('')

  // 응답이 오면 목록을 바꾼다. 늦게 온 옛 응답은 버린다(계정 이름을 바꿔 다시 불러온 경우).
  const latest = useRef(0)
  function fetchRepos(name?: string): Promise<void> {
    const n = ++latest.current
    return listGithubRepos(name).then(
      (list) => {
        if (latest.current !== n) return
        setRepos(list.repos)
        setSignedIn(list.signed_in)
        setTruncated(list.truncated === true)
        setLoadError(null)
        setLoading(false)
      },
      (err: unknown) => {
        if (latest.current !== n) return
        setRepos(null)
        setTruncated(false) // 실패하면 앞 목록의 「500개까지만」 안내도 내린다
        setLoadError(err instanceof ApiError ? err.message : '저장소 목록을 불러오지 못했어요.')
        setLoading(false)
      },
    )
  }

  function load(name?: string) {
    setLoading(true)
    setLoadError(null)
    setSelected(null)
    void fetchRepos(name)
  }

  // 로그인한 사람은 계정 이름 없이 바로 자기 저장소를 불러온다(처음 loading은 위에서 true로 시작).
  useEffect(() => {
    if (user) void fetchRepos()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 로그인한 사람이 바뀔 때만 다시 부른다
  }, [user?.github_id])

  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (repos ?? []).filter((r) => !q || r.full_name.toLowerCase().includes(q) || r.description.toLowerCase().includes(q))
  }, [repos, filter])

  function submitAccount(event: FormEvent) {
    event.preventDefault()
    if (account.trim() && !loading) load(account.trim())
  }

  return (
    <div className="ps-gh-picker">
      {user ? (
        <p className="ps-gh-note">
          <strong>{user.login}</strong> 계정으로 접근할 수 있는 저장소예요(CPC GitHub App을 설치한 저장소, 비공개 포함).
        </p>
      ) : (
        <form className="ps-gh-account" onSubmit={submitAccount}>
          <input
            className="ps-gh-input"
            placeholder="GitHub 계정 이름(예: jh3779)"
            value={account}
            onChange={(event) => setAccount(event.target.value)}
            aria-label="GitHub 계정 이름"
          />
          <button type="submit" className="ps-gh-button" disabled={!account.trim() || loading}>
            {loading ? '불러오는 중…' : '공개 저장소 불러오기'}
          </button>
        </form>
      )}
      {!user && <p className="ps-gh-note">로그인하지 않으면 공개 저장소만 보여요(GitHub 제한: 한 시간에 60번).</p>}
      {loadError && (
        <p className="ps-gh-error">
          {loadError}
          {user && (
            <button type="button" className="ps-gh-link" onClick={() => load()}>
              다시 불러오기
            </button>
          )}
        </p>
      )}
      {user && loading && <p className="ps-gh-note">불러오는 중…</p>}
      {repos && (
        <>
          <input
            className="ps-gh-input ps-gh-filter"
            placeholder={`저장소 ${repos.length}개 중에서 찾기`}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            aria-label="저장소 찾기"
          />
          {shown.length === 0 ? (
            <p className="ps-gh-note">{repos.length === 0 ? (signedIn ? '접근할 수 있는 저장소가 없어요 — CPC GitHub App을 저장소에 설치했는지 확인해 주세요.' : '공개 저장소가 없어요.') : '찾는 저장소가 없어요.'}</p>
          ) : (
            <ul className="ps-gh-list" role="listbox" aria-label="GitHub 저장소">
              {shown.map((repo) => (
                <li key={repo.full_name}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={selected === repo.full_name}
                    className={`ps-gh-item${selected === repo.full_name ? ' ps-gh-item--selected' : ''}`}
                    onClick={() => setSelected(repo.full_name)}
                  >
                    <span className="ps-gh-item-name">
                      {repo.full_name}
                      {repo.private && <span className="ps-gh-badge">비공개</span>}
                    </span>
                    {repo.description && <span className="ps-gh-item-desc">{repo.description}</span>}
                    {repo.updated_at && <span className="ps-gh-item-date">최근 변경 {repo.updated_at.slice(0, 10)}</span>}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="ps-gh-actions">
            <button type="button" className="ps-gh-button ps-gh-button--primary" disabled={!selected || busy} onClick={() => selected && onPick(selected)}>
              {busy ? '받아서 분석 중…' : selected ? `${selected} 분석` : '저장소를 고르세요'}
            </button>
          </div>
          {selected && repos.find((r) => r.full_name === selected)?.private && (
            <p className="ps-gh-note">비공개 저장소는 분석은 되지만, 배포한 서버에서 앱을 실행(공개 저장소만)할 수는 없어요.</p>
          )}
        </>
      )}
      {truncated && (
        <p className="ps-gh-note">최근에 바뀐 저장소 500개까지만 불러왔어요. 목록에 없으면 아래에 「계정/저장소」를 직접 넣어 주세요.</p>
      )}
      <form
        className="ps-gh-account"
        onSubmit={(event) => {
          event.preventDefault()
          if (FULL_NAME.test(direct.trim()) && !busy) onPick(direct.trim())
        }}
      >
        <input
          className="ps-gh-input"
          placeholder="계정/저장소 직접 입력(예: jh3779/Stutee)"
          value={direct}
          onChange={(event) => setDirect(event.target.value)}
          aria-label="저장소 이름 직접 입력"
        />
        <button type="submit" className="ps-gh-button" disabled={!FULL_NAME.test(direct.trim()) || busy}>
          이름으로 분석
        </button>
      </form>
      {error && <p className="ps-gh-error">{error}</p>}
    </div>
  )
}
