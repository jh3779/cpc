import { cleanMfaCode } from '../../../lib/mfaCode'
import './MfaCodeInput.css'

// 실제 배포 모드(aws-start)에서 인증 앱의 MFA 코드를 받는 칸. 코드는 이 요청에만 쓰고 서버도 저장하지 않는다.
// maxLength는 두지 않는다 — 「123 456」을 붙여 넣으면 숫자를 고르기 전에 브라우저가 잘라 버린다(길이는 cleanMfaCode가 자른다).
export default function MfaCodeInput({
  value,
  onChange,
  disabled,
  label = 'MFA 코드(인증 앱의 6자리)',
}: {
  value: string
  onChange: (next: string) => void
  disabled?: boolean
  label?: string
}) {
  return (
    <label className="ps-mfa-code">
      <span className="ps-mfa-code-label">{label}</span>
      <input
        className="ps-mfa-code-input"
        type="text"
        inputMode="numeric"
        autoComplete="one-time-code"
        pattern="[0-9]{6}"
        placeholder="000000"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(cleanMfaCode(event.target.value))}
      />
    </label>
  )
}
