import './NextStep.css'

// 각 단계 끝의 「다음」 버튼. 앞 단계가 끝나지 않았으면 누를 수 없고, 왜 안 되는지 바로 아래에 적는다.
export default function NextStep({
  label,
  onClick,
  disabledReason,
}: {
  label: string
  onClick?: () => void
  disabledReason?: string | null
}) {
  const disabled = Boolean(disabledReason) || !onClick
  return (
    <div className="ps-next-step">
      <button type="button" className="ps-next-step-button" disabled={disabled} onClick={onClick}>
        {label} →
      </button>
      {disabledReason && <p className="ps-next-step-reason">{disabledReason}</p>}
    </div>
  )
}
