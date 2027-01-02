const STEPS = ['준비', '설계·승인', '배포'] as const

export type StartStep = (typeof STEPS)[number]

// 새 프로젝트를 만드는 단계 표시. 아직 갈 수 없는 단계는 글자로만 보여 준다.
function StartSteps({ current }: { current: StartStep }) {
  return (
    <ol aria-label="새 프로젝트 단계" className="mt-4 mb-6 flex gap-1 overflow-x-auto border-b border-line font-semibold whitespace-nowrap">
      {STEPS.map((step, index) => (
        <li
          key={step}
          aria-current={step === current ? 'step' : undefined}
          className="border-b-3 border-transparent px-2.5 py-3 text-muted aria-[current=step]:border-primary aria-[current=step]:text-primary-ink"
        >
          <span className="mr-2">{index + 1}</span>
          {step}
        </li>
      ))}
    </ol>
  )
}

export default StartSteps
