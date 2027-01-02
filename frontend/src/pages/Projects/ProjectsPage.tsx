import cloudArt from '../../assets/cloud-art.svg'
import { usePageTitle } from '../../hooks/usePageTitle'

// 프로젝트 홈의 첫 진입 화면(프로젝트가 아직 없을 때). 프로젝트 목록은 다음에 만든다.
function ProjectsPage() {
  usePageTitle('프로젝트')

  return (
    <main className="mx-auto max-w-[1510px] px-[3.5%] pt-7 pb-[100px] max-desktop:pt-5">
      <section className="rounded-[22px] bg-[#edf1f8] px-5 py-[60px] text-center max-desktop:px-2 max-desktop:py-5">
        <img src={cloudArt} alt="" className="mx-auto block h-auto w-[360px] max-w-full" />
        <h1 className="mt-4 text-[21px] font-bold">첫 번째 프로젝트를 시작해 보세요</h1>
        <p className="mt-2 mb-[22px] leading-relaxed text-muted">저장소를 선택하면 CPC가 실행 환경을 분석하고 설계 초안을 제안해요.</p>
        {/* 버튼이 갈 화면은 아직 없다 */}
        <button type="button" disabled className="rounded-control bg-primary px-[19px] py-[13px] font-semibold text-white disabled:opacity-60">
          ＋ 새 프로젝트 생성
        </button>
        <p className="mt-3 text-caption text-muted">프로젝트 만들기는 준비 중이에요.</p>
      </section>
    </main>
  )
}

export default ProjectsPage
