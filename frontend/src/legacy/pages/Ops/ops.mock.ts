import type { OpsOverviewData } from '../../../types/ops'

// 피그마 "04 운영" 예시값. 서버 연동 전까지 이 데이터로 화면을 채운다.
export const MOCK_OPS_OVERVIEW: OpsOverviewData = {
  summaryLine: 'Flask 팀 테스트 · 총 7일 중 5일이 지난 데모 · 운영 상태 모의 예시',
  statusCards: [
    {
      label: '앱 접속 확인',
      value: '모의 확인 완료',
      note: '실제 접속 테스트는 실행하지 않았어요.',
    },
    {
      label: '서버 상태',
      value: '실행 중 (모의)',
      note: '실제 EC2 상태를 조회한 값이 아니에요.',
    },
    {
      label: '종료까지',
      value: '2일',
      note: '총 7일 테스트의 모의 일정이에요.',
    },
  ],
  testAddress: {
    badgeLabel: '예시 주소 · 실제 앱 아님',
    url: 'https://team-test.example/app',
  },
  attention: {
    received: true,
    countLabel: '2건 (모의)',
    note: '모의 예시예요. 실제 자원을 조회한 결과가 아니에요.',
    entries: [
      { id: 'app-server', kind: 'instance', wholeKind: false, name: '앱 실행 서버', reasons: [{ label: '만료 임박', detail: '남은 2일 (모의 일정)' }] },
      { id: 'error-log', kind: 'log_group', wholeKind: false, name: '오류 확인 기록', reasons: [{ label: '확인하지 못함', detail: '실제 로그 그룹 조회 전' }] },
    ],
  },
  resources: [
    { id: 'app-server', name: '앱 실행 서버', statusLabel: 'EC2 · 모의 실행 중' },
    { id: 'error-log', name: '오류 확인 기록', statusLabel: 'CloudWatch Logs · 수집 미확인' },
    { id: 'postgresql', name: 'PostgreSQL', statusLabel: 'RDS · 할당 용량 20 GB (모의)' },
  ],
  resourceDetails: [
    {
      id: 'app-server',
      name: '앱 실행 서버',
      statusLabel: '선택됨',
      rows: [
        { label: '먼저 볼 것', value: '만료 임박 — 남은 2일 (모의 일정)' },
        { label: '서비스 / 앱', value: 'EC2 / Flask · 포트 5000' },
        { label: '접속 확인', value: '모의 확인 완료 · 실제 네트워크 미검증' },
        { label: '접속 범위', value: '팀원 접속 방식 확인 필요' },
        { label: '일정 / 비용', value: '종료까지 2일 (모의) · 실제 예상 요금 미산정' },
      ],
    },
    {
      id: 'error-log',
      name: '오류 확인 기록',
      statusLabel: '선택됨',
      rows: [
        { label: '먼저 볼 것', value: '확인하지 못함 — 실제 로그 그룹 조회 전' },
        { label: '서비스 / 앱', value: 'CloudWatch Logs' },
        { label: '수집 상태', value: '수집 미확인 · 실제 로그 그룹 조회 전' },
        { label: '접속 범위', value: '책임자만 조회 (계획)' },
        { label: '일정 / 비용', value: '보존 기한 미정 · 실제 예상 요금 미산정' },
      ],
    },
    {
      id: 'postgresql',
      name: 'PostgreSQL',
      statusLabel: '선택됨',
      rows: [
        { label: '서비스 / 앱', value: 'RDS PostgreSQL' },
        { label: '포함 여부', value: '운영 현황에 포함 (모의)' },
        { label: '할당 저장 용량', value: '20 GB (모의) · 실제 사용량 아님' },
        { label: '실제 사용량', value: 'P1 계측 전 · 현재 미확인' },
        { label: '접속 범위', value: '테스트 계정 조회 권한 확인 필요' },
      ],
    },
  ],
  suggestion: {
    badgeLabel: '작업 제안 · 디자인만',
    message: '테스트가 끝났나요? 더 필요하면 기간을 늘리고, 끝났다면 백업과 정리를 검토하세요.',
    actions: [{ label: '기간 늘리기' }, { label: '백업 검토' }, { label: '정리 검토' }],
  },
  footnoteLines: [
    '희망 예산 $10은 목표 금액이며 요금 산정값이 아니에요. 실제 사용 요금이나 운영 상태는 확인하지 않았어요.',
    '이 화면은 모의 운영 시안이에요. 위 작업 제안은 연결되지 않았으며, 실제 AWS 작업을 수행하지 않아요.',
  ],
}
