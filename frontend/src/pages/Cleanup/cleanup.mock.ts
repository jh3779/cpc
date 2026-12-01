import type {
  CleanupApprovalData,
  CleanupPlanData,
  CleanupReReviewData,
  CleanupResultData,
} from '../../types/cleanup'

export const MOCK_PROJECT_LABEL = 'flask-postgres-basic · 테스트 환경'

export const MOCK_CLEANUP_PLAN: CleanupPlanData = {
  project: MOCK_PROJECT_LABEL,
  overdue: false,
  resources: [
    { name: '테스트 앱 서버 (EC2)', plan: '삭제', status: '실행 중' },
    { name: '프로젝트 DB (RDS)', plan: '백업 후 삭제', status: '사용 중' },
    { name: '연결 디스크 (EBS)', plan: '삭제', status: '사용 중' },
    { name: '앱 로그', plan: '14일 보존', status: '보존 선택' },
  ],
  backupTargets: [{ target: '프로젝트 DB (RDS)', retention: '7일', cost: '약 300원 / 7일' }],
  backupName: 'cpc-db-20261130',
  backupRetentionLabel: '2026.12.07 18:00까지 · 7일',
}

export const MOCK_CLEANUP_APPROVAL: CleanupApprovalData = {
  project: MOCK_PROJECT_LABEL,
  backupRow: { name: 'cpc-db-20261130', retention: '7일 · 12/07까지', cost: '약 300원 / 7일' },
  deleteSection: [
    {
      label: '삭제',
      value: ['테스트 앱 서버 (EC2) · 프로젝트 DB (RDS)', '연결 디스크 (EBS)'],
    },
    { label: '보존', value: 'DB 백업 7일 · 앱 로그 14일' },
  ],
  costNoteLines: ['삭제를 시작하면 앱 접속이 중단돼요.', '남겨 둔 백업과 앱 로그에는 저장 비용이 생겨요.'],
  checklistLabel: '삭제 대상과 남는 백업을 확인했어요',
}

export const MOCK_CLEANUP_RETRY_APPROVAL: CleanupApprovalData = {
  project: MOCK_PROJECT_LABEL,
  backupRow: { name: 'cpc-db-20261130', retention: '7일 · 12/07까지', cost: '약 300원 / 7일' },
  deleteSection: [
    { label: '삭제 재시도', value: '연결 디스크 (EBS)만' },
    { label: '재시도 제외', value: 'EC2 삭제 확인 완료 · RDS 확인 중' },
    { label: '보존', value: 'DB 백업 7일 · 앱 로그 14일' },
  ],
  costNoteLines: [
    '앱 서버는 이미 삭제됐어요. 앱에 접속할 수 없어요.',
    'EBS가 남은 동안, 백업·로그를 보존하는 동안 비용이 생겨요.',
  ],
  checklistLabel: '삭제 대상과 남는 백업을 확인했어요',
}

export const MOCK_CLEANUP_RESULT: CleanupResultData = {
  project: MOCK_PROJECT_LABEL,
  approverName: '김민수 · 예시',
  approvedAtLabel: '2026.11.30 18:05 KST · 예시',
  rows: [
    { resource: 'EC2', status: '삭제 확인 완료', detail: '실제 삭제 확인' },
    { resource: 'RDS', status: '삭제 확인 중', detail: '완료로 보지 않아요' },
    { resource: 'DB 백업', status: '보존 중', detail: ['cpc-db-20261130', '7일 · 12/07까지'] },
    { resource: '연결 디스크 (EBS)', status: '삭제 실패 · 자원 남아 있음', detail: '삭제 권한 부족' },
    { resource: '앱 로그', status: '보존 중', detail: '14일 보존' },
  ],
  remainingCostLines: [
    'EBS가 남아 저장 비용이 계속 생겨요.',
    'DB는 삭제 확인 전까지 비용이 남을 수 있어요.',
    '백업과 보존한 로그에도 저장 비용이 남아요.',
  ],
}

export const MOCK_CLEANUP_REREVIEW: CleanupReReviewData = {
  project: MOCK_PROJECT_LABEL,
  retryRows: [{ resource: '연결 디스크 (EBS)', action: '삭제 재요청', reason: '삭제 권한 부족' }],
  permissionNoteLines: ['EBS 삭제 권한을 확인한 뒤 새 승인을 요청해요.', '남아 있는 동안 저장 비용이 계속 생겨요.'],
  preserveRow: { name: 'cpc-db-20261130', retention: '7일 · 12/07까지', cost: '약 300원 / 7일' },
  preserveNoteLines: [
    'DB 백업과 앱 로그는 그대로 남겨요.',
    'EC2는 삭제 확인 완료, RDS는 확인 중이라 재시도에서 제외해요.',
  ],
}
