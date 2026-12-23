import type { ApprovalRequestData, DeployOverviewData } from '../../../types/deploy'

// 피그마 "03 배포" 예시값. 서버 연동 전까지 이 데이터로 화면을 채운다.
export const MOCK_PLAN_ID = 'plan-flask-postgres-basic-202611300201-95afc521186f'

export const MOCK_IAM_ROLE_ARN = 'arn:aws:iam::123456789012:role/CPC-Agent'

export const MOCK_DEPLOY_OVERVIEW: DeployOverviewData = {
  project: 'flask-postgres-basic',
  summaryLine: '팀 테스트 Flask · 총 7일 · DB 제외 · 희망 예산 $10은 목표 금액이에요.',
  resources: [
    {
      name: '앱 실행 서버',
      type: 'EC2',
      description: 'Flask 앱을 실행해요. 포트 5000의 팀 접속 범위를 먼저 정해야 해요.',
    },
    {
      name: '오류 확인 기록',
      type: 'CloudWatch Logs',
      description: '앱 실행 기록을 모을 로그 그룹 계획이에요. 실제 수집 상태는 확인 전이에요.',
    },
    {
      name: 'PostgreSQL 제외',
      type: '이번 초안에 DB 없음',
      description: '화면과 응답만 확인하는 테스트이므로, 데이터베이스 자원은 계획에서 제외했어요.',
    },
  ],
  checklist: [
    {
      id: 'account',
      label: '01 계정·권한',
      description: '어느 AWS 계정을 쓸지, 필요한 권한이 있는지 아직 확인하지 않았어요.',
    },
    {
      id: 'access',
      label: '02 접속 범위',
      description: '팀원만 접속할지, 외부에서도 접근할지 정해야 해요.',
    },
    {
      id: 'fee',
      label: '03 예상 요금',
      description: '실제 예상 요금은 미산정이에요. 희망 예산 $10은 요금 견적이 아니에요.',
    },
  ],
}

export const MOCK_APPROVAL_REQUEST: ApprovalRequestData = {
  planId: MOCK_PLAN_ID,
  digest: 'e360d37a9c1f4e8b2d6a0753f8c91ab4de02f716',
  statusLabel: '승인 대기',
  title: '생성 승인 요청서',
  basisLabel: '근거 확정된 설계서 v1',
  confirmationCode: 'e360d37a',
  expiresAtLabel: '응답 만료 11-30 03:01 · 응답이 없으면 아무것도 만들지 않아요',
  resourceRows: [
    {
      name: 'Security Group',
      sub: 'server-guard-flask-postgres-basic-ssm-sg-95afc521186f',
      spec: 'inbound 없음 · outbound 443',
      statusLabel: '만들 예정',
    },
    {
      name: 'IAM 역할 (서버용)',
      sub: 'sg-flask-postgres-basic-ssm-role-95afc521186f',
      spec: 'SSM 접속용 · AmazonSSMManagedInstanceCore',
      statusLabel: '만들 예정',
    },
    {
      name: '인스턴스 프로필',
      sub: 'sg-flask-postgres-basic-ssm-profile-95afc521186f',
      spec: '위 역할을 서버에 연결',
      statusLabel: '만들 예정',
    },
    {
      name: 'EC2',
      sub: '생성 후 정해져요',
      spec: 't3.micro · 데이터 8GB · 공인 IP · IMDSv2',
      statusLabel: '만들 예정',
    },
    {
      name: 'RDS PostgreSQL',
      sub: 'sg-flask-postgres-basic-db-95afc521186f',
      spec: 'db.t3.micro · 20GB · 암호화 · 비공개',
      statusLabel: '만들 예정',
    },
    {
      name: 'CloudWatch 로그 그룹',
      sub: '/sg/flask-postgres-basic-95afc521186f/app',
      spec: '보존 14일',
      statusLabel: '만들 예정',
    },
  ],
  fee: {
    cards: [
      { label: '켜 두는 동안 하루', value: '[하루 금액]' },
      { label: '7일 합계', value: '[7일 금액]' },
      { label: '희망 예산', value: '$10' },
    ],
    note: '가장 큰 비중은 RDS예요. 쓰지 않을 때 EC2를 멈추면 줄일 수 있어요.',
  },
  conditions: [
    { label: '접속', value: '외부에서 들어오는 연결 없음 · SSM으로만' },
    { label: '책임자 · 용도', value: 'owner · 외부 프로젝트 적용 시험' },
    { label: '사용 기한', value: '2026-12-07 · 지나면 정리 여부를 다시 물어요' },
    { label: '실행 권한', value: '연결된 IAM 역할 · 이 역할이 허용하는 일만 해요' },
  ],
  preChecks: [
    { label: '설계서 확정', value: '✓ v1' },
    { label: 'IAM 역할 연결', value: '✓ 설계에서' },
  ],
  gate: {
    verdict: 'allow',
    message:
      '확인 코드 e360d37a는 같은 계획인지 알아보는 코드예요. 설계서가 바뀌면 코드도 달라지고 다시 승인해야 해요.',
  },
  digestMismatch: false,
}
