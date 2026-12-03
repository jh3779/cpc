// 실제 배포 모드(aws-start)의 MFA 코드 형식 — 서버(web_backend.valid_mfa_code)와 같다: ASCII 숫자 6자리.
export const MFA_CODE_PATTERN = /^[0-9]{6}$/

// 숫자만 남기고 6자리로 자른다(붙여 넣은 공백·하이픈 등은 버린다). 전각 숫자는 받지 않는다.
export function cleanMfaCode(raw: string): string {
  return raw.replace(/[^0-9]/g, '').slice(0, 6)
}
