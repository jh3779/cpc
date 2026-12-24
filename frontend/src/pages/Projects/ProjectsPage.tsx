import { Navigate } from 'react-router'
import { useAuth } from '../../hooks/useAuth'
import { usePageTitle } from '../../hooks/usePageTitle'
import HomeArt from './HomeArt'

// 프로젝트 홈의 첫 진입 화면(프로젝트가 아직 없을 때). 프로젝트 목록은 다음에 만든다.
function ProjectsPage() {
  usePageTitle('프로젝트')
  const { status, enabled, user } = useAuth()

  // 로그인을 쓰는 서버에서 로그인하지 않았으면 첫 화면으로 보낸다. 실제 차단은 서버가 한다.
  if (status === 'loading') return <p className="p-10 text-center text-muted">확인 중…</p>
  if (enabled && !user) return <Navigate to="/" replace />

  return (
    <main className="mx-auto max-w-[1510px] px-[3.5%] pt-7 pb-[100px] max-desktop:pt-5">
      <section className="rounded-[22px] bg-[#edf1f8] px-5 py-[60px] text-center max-desktop:px-2 max-desktop:py-5">
        <HomeArt />
        <h1 className="mt-4 text-[21px] font-bold">첫 번째 프로젝트를 시작해 보세요</h1>
        <p className="mt-2 mb-[22px] leading-relaxed text-muted">저장소를 선택하면 CPC가 실행 환경을 분석하고 설계 초안을 제안해요.</p>
        {/* 버튼이 갈 화면은 아직 없다 */}
        <button type="button" aria-disabled="true" title="준비 중이에요" className="rounded-control bg-primary px-[19px] py-[13px] font-semibold text-white">
          ＋ 새 프로젝트 시작
        </button>
      </section>
    </main>
  )
}

export default ProjectsPage
