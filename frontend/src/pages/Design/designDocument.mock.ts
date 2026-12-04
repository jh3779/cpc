import type { DesignDocumentData } from '../../types/designDocument'

// 피그마 "02 설계 · 화면 설계 · 신규" 예시값. 서버 연동 전까지 이 데이터로 화면을 채운다.
export const MOCK_DESIGN_DOCUMENT: DesignDocumentData = {
  planId: 'plan-flask-postgres-basic-202611300201-95afc521186f',
  project: 'flask-postgres-basic',
  title: 'flask-postgres-basic 테스트 환경 설계서',
  reviewStatusLabel: '검토 중',
  authoredBy: 'CPC 자동 작성 · 규칙 기반',
  draftVersion: 'v1',
  createdAtLabel: '2026-11-30',
  summary: {
    description:
      'Flask 웹 앱(flask-postgres-basic)을 7일 동안 팀이 테스트할 수 있도록 EC2 1대와 RDS PostgreSQL 1개를 만들어요. 외부에서 들어오는 연결은 열지 않고 팀원은 SSM으로만 접속해요. 사용 기한(2026-12-07)이 지나면 정리 여부를 다시 물어요.',
    cards: [
      { label: '앱', value: 'Flask :5000' },
      { label: '서버', value: 'EC2 t3.micro' },
      { label: 'DB', value: 'PostgreSQL' },
      { label: '기간', value: '7일' },
      { label: '예산', value: '$10' },
    ],
  },
  analysis: {
    description: '프로젝트 파일을 정해진 규칙으로 읽은 결과예요. .env 같은 비밀 파일은 열지 않았어요.',
    rows: [
      { item: '종류', judgment: '웹 앱', basis: 'app.py' },
      { item: '프레임워크', judgment: 'Flask 3.0', basis: 'requirements.txt · flask==3.0.0' },
      { item: '포트', judgment: '5000', basis: 'app.py · app.run(port=5000)' },
      { item: 'DB', judgment: 'PostgreSQL', basis: 'requirements.txt · psycopg2-binary==2.9.9' },
    ],
  },
  resources: {
    rows: [
      {
        name: 'EC2',
        spec: 't3.micro · 데이터 8GB · 공인 IP 있음 · IMDSv2',
        reason: 'Flask 앱(:5000)을 실행해요',
        locked: false,
      },
      {
        name: 'RDS',
        spec: 'PostgreSQL · db.t3.micro · 20GB · 암호화 · 비공개',
        reason: 'psycopg2-binary로 PostgreSQL에 연결해요',
        locked: false,
      },
      {
        name: 'Security Group',
        spec: 'inbound 없음 · outbound 443',
        reason: '외부 접속을 막아요',
        locked: true,
      },
      {
        name: 'SSM',
        spec: 'Session Manager · IAM 인스턴스 프로필',
        reason: '포트를 열지 않고 접속해요',
        locked: true,
      },
      {
        name: 'CloudWatch Logs',
        spec: '보존 14일',
        reason: '앱 오류를 모아 봐요',
        locked: false,
      },
    ],
  },
  security: {
    notes: [
      '외부에서 들어오는 연결은 열지 않아요 (Security Group inbound 없음).',
      '팀원은 SSM Session Manager로만 서버에 접속해요.',
      'RDS는 외부에 공개하지 않고 저장 공간을 암호화해요.',
      '전체 권한(AdministratorAccess)은 쓰지 않아요.',
    ],
  },
  operations: {
    owner: null,
    purpose: '외부 프로젝트 적용 시험',
    usagePeriod: '7일 · 2026-12-07까지 · 지나면 정리 여부를 다시 물어요',
    estimatedCost: '배포 단계에서 확인 · 희망 예산 $10',
  },
  toc: [
    { id: 'summary', label: '1. 요약', status: 'done' },
    { id: 'analysis', label: '2. 분석 근거', status: 'done' },
    { id: 'resources', label: '3. 구성', status: 'done' },
    { id: 'security', label: '4. 보안 · 접속', status: 'done' },
    { id: 'operations', label: '5. 운영 정보', status: 'pending' },
    { id: 'iam', label: '다음 · IAM 역할', status: 'pending' },
  ],
  gate: {
    verdict: 'allow',
    message: '허용 범위 안이에요 · 통과',
  },
  todo: {
    remainingCount: 2,
    message: '책임자가 아직 미정이에요. 설계서 편집은 준비 중이라 지금은 바꿀 수 없어요(배포 준비는 할 수 있어요).',
  },
  iamOptions: [
    {
      id: 'template',
      title: '템플릿으로 설정',
      recommended: true,
      estimatedMinutesLabel: '약 2분',
      description: '링크로 AWS 콘솔에 넘어가 CloudFormation으로 한 번에 만들어요.',
    },
    {
      id: 'manual',
      title: '직접 설정',
      estimatedMinutesLabel: '약 10분',
      description: 'IAM 콘솔에서 단계별로 만들어요.',
    },
  ],
}
