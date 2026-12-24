import { Link } from 'react-router'
import { useAuth } from '../../hooks/useAuth'
import { apiUrl } from '../../lib/apiClient'
import { GITHUB_PATH } from '../../lib/githubPath'

function GitHubMark() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d={GITHUB_PATH} />
    </svg>
  )
}

// 로그인 상태에 맞는 시작 버튼. note를 켜면 버튼 아래에 설명을 붙인다.
const BASE =
  'inline-flex cursor-pointer items-center justify-center gap-3 rounded-[13px] bg-[#253249] font-semibold text-white shadow-[0_6px_16px_#29375214] transition-transform hover:-translate-y-0.5 hover:bg-[#344664] disabled:pointer-events-none disabled:opacity-60'

const SIZES = {
  intro: 'mt-[25px] min-w-[255px] px-8 py-3.5 text-[15px]', // 첫 칸: 넓은 버튼
  inline: 'mt-[25px] px-8 py-3.5 text-[15px] max-desktop:mt-3 max-desktop:px-[15px] max-desktop:py-2.5', // 마지막 칸
  compact: 'px-4 py-2.5 text-caption', // 위쪽 줄
}

function LoginButton({ size, note = false }: { size: keyof typeof SIZES; note?: boolean }) {
  const { status, enabled, user } = useAuth()
  const className = `${BASE} ${SIZES[size]}`

  let action
  let text = ''
  if (status === 'loading') {
    action = (
      <button type="button" className={className} disabled>
        확인 중…
      </button>
    )
  } else if (status === 'error' || (enabled && !user)) {
    // 서버에 닿지 못해도 GitHub 로그인 버튼을 보여 준다. 서버가 없으면 누른 뒤 이동에서 실패한다
    text = 'CPC GitHub App을 설치한 저장소를 읽기 전용으로 사용해요.'
    action = (
      // 서버가 GitHub로 보내는 주소라 화면 안 이동(Link)이 아니라 일반 링크로 연다
      <a className={className} href={apiUrl('/api/auth/login')}>
        <GitHubMark />
        GitHub로 계속하기
      </a>
    )
  } else {
    text = user ? `@${user.login} 계정으로 로그인했어요.` : '이 서버는 로그인 없이 사용할 수 있어요.'
    action = (
      <Link className={className} to="/projects">
        {user ? '프로젝트로 가기' : '시작하기'}
      </Link>
    )
  }

  return (
    <>
      {action}
      {note && (
        <p className="mt-3.5 text-caption text-muted">
          {text}
        </p>
      )}
    </>
  )
}

export default LoginButton
