// 실제 배포 모드(aws-start)가 **실제로 하는** 범위를 화면이 말하는 문구 — 고정 예시(팀 테스트 · 7일 · $10)나 「팀원 접속 확인」 대신 쓴다.
// 근거: D-091 ①(서버 1대 · 만든 뒤 50분에 CPC가 지우기를 시도하고(2026-12-05(토) 보탬: CPC가 켜져 있을 때) EC2에는 50분 자체 종료를 예약 · 코드는 금액을 계산하지 않음)·③(인바운드 0 — 앱 응답은
// 서버 안에서 SSM으로 확인). 숫자 50은 서버의 AUTO_TEARDOWN_AFTER·SELF_TERMINATE_MINUTES와 같아야 한다(tests/test_aws_start_scope_copy.py가 대조).
// 금액은 D-091이 정한 승인된 금액 상한($5) 하나만 적는다 — CPC는 금액을 계산·강제하지 않는다(서버 1대·50분은 「사용 범위」이지 요금 상한이 아니다, #245 리뷰).
export const AWS_START_SCOPE = {
  title: '실제 AWS에 서버 1대를 50분 동안 띄워 봐요',
  chip: '서버 1대 · 50분 뒤 삭제 시도(CPC를 켜 둘 때) · 외부 접속 없음',
  ttl: '50분 뒤 삭제 시도 — CPC를 켜 둬야 해요(설계서의 기한은 이 모드에서 쓰지 않아요)',
  ttlShort: '50분 뒤 삭제 시도(CPC를 켜 둘 때)',
  purpose: '실제 AWS 배포 시험',
  budgetLabel: '금액 상한',
  budgetValue: '$5(승인됨)',
  budget: '승인된 금액 상한 $5 — CPC가 금액을 계산하거나 강제하지 않아요. 청구액은 AWS 청구서에서 확인해요.',
  goalNote: '실제 배포 모드의 범위예요 — 서버 1대만, CPC를 켜 두면 만든 뒤 50분에 지우기를 시도해요. 들어오는 연결을 열지 않아 팀원 브라우저로는 열 수 없고, 앱 응답은 서버 안에서 확인해요.',
  accessLabel: '외부 접속',
  access: '없음(앱 응답은 서버 안에서 확인)',
  costLabel: '사용 범위',
  cost: '서버 1대 · 50분',
  confirm: '범위를 확인했어요 — 서버 1대 · 50분 뒤 삭제 시도(CPC를 켜 둘 때) · 승인된 금액 상한 $5(CPC가 금액을 계산하거나 강제하지 않아요)',
  confirmDone: '✓ 범위 확인(승인 때 확인됨)',
  missing: '범위 확인',
  // 요청서·개요(#245가 남긴 곳)
  feeTitle: '2. 사용 범위와 금액 상한',
  checklistFeeLabel: '03 사용 범위',
  checklistFee: '서버 1대 · 50분 뒤 삭제 시도(CPC를 켜 둘 때) — 금액은 CPC가 계산하지 않아요',
  conditionText: '계정·권한 확인 + 범위(서버 1대 · 50분 뒤 삭제 시도, CPC를 켜 둘 때) 확인 + MFA + 사용자의 명시적 승인',
  checkLabel: '범위 확인',
  // 설계 화면 — 분석 전에는 예시 설계서(팀 테스트·DB·희망 예산)를 보이지 않는다
  designEmpty: '아직 설계서가 없어요. 위에서 프로젝트를 분석하면 이 모드의 설계서를 보여 줘요 — 예시 설계서는 실제 배포 모드의 범위와 달라 보여 주지 않아요.',
  exampleNext: '다음 · 설계 화면 보기',
  // 운영 화면 — 들어오는 연결이 없고 정리 화면도 쓰지 않는다
  opsTitle: '만든 서버의 상태를 확인해요 — 외부 접속 없음',
  opsAddressTitle: '외부 접속 주소',
  opsAddressBadge: '없음',
  opsAddressText: '들어오는 연결을 열지 않아 외부 주소가 없어요. 앱 응답은 배포 화면의 「앱 응답 확인」(서버 안에서)으로 봐요.',
  opsDelete: '삭제는 배포 화면의 「이번 배포 되돌리기」로 해요 — 지우지 않으면 CPC를 켜 둔 경우 만든 뒤 50분에 지우기를 시도해요.',
  opsExpiryLabel: '삭제 시도 규칙',
  opsExpiry: '만든 뒤 50분에 삭제 시도(CPC를 켜 둘 때) — 정확한 시각은 배포 화면의 되돌리기 카드(설계서의 만료일 태그는 이 모드에서 쓰지 않아요)',
}

// 요청서 「사용 범위와 금액 상한」 카드 — 금액은 위의 승인된 상한 값 하나만 쓴다
export const AWS_START_FEE_CARDS = [
  { label: AWS_START_SCOPE.costLabel, value: AWS_START_SCOPE.cost },
  { label: AWS_START_SCOPE.budgetLabel, value: AWS_START_SCOPE.budgetValue },
]
