import { useOutletContext } from 'react-router'
import { usePageTitle } from '../../../hooks/usePageTitle'
import type { Analyze } from '../useAnalyze'
import AnalysisCard from './AnalysisCard'
import RepoPicker from './RepoPicker'

// 1단계 준비: 저장소와 배포 조건을 정하는 화면
function PreparePage() {
  usePageTitle('새 프로젝트 준비')
  const analyze = useOutletContext<Analyze>()

  return (
    <section className="rounded-[14px] border border-line bg-surface px-[22px] py-5">
      <h2 className="text-[19px] font-bold">어떤 저장소를 올릴까요?</h2>
      <p className="mt-1 mb-3.5 text-caption text-muted">고르면 바로 기본 브랜치의 최신 코드를 읽어요. 받은 코드는 분석 뒤 지워요.</p>
      <RepoPicker onPick={(repo) => void analyze.start(repo)} />
      <AnalysisCard {...analyze} />
    </section>
  )
}

export default PreparePage
