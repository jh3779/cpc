import { Link, Outlet } from 'react-router'
import StartSteps from './StartSteps'
import { useAnalyze } from './useAnalyze'

// 준비 → 설계·승인 → 배포가 함께 쓰는 틀. 고른 저장소의 분석을 들고 있다가 Outlet 자리의 화면에 넘긴다.
function DeployFlow() {
  const analyze = useAnalyze()
  const { state } = analyze
  const title = state.status === 'idle' ? '새 프로젝트' : state.repo.split('/')[1]

  return (
    <main className="mx-auto max-w-[1190px] px-[3.5%] pt-7 pb-[100px] max-desktop:pt-5">
      <Link to="/projects" className="inline-block rounded-control border border-line bg-surface px-3.5 py-2.5 hover:bg-primary-soft">
        ‹ 프로젝트 홈
      </Link>
      <h1 className="mt-4 text-[28px] font-bold wrap-anywhere max-desktop:text-[23px]">{title}</h1>
      <StartSteps current="준비" />
      <Outlet context={analyze} />
    </main>
  )
}

export default DeployFlow
