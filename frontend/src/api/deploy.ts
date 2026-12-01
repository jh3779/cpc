// 배포 화면이 실제 서버와 연결될 때 쓸 API 계약.
// code/server_guard의 webapp.py는 지금 로컬 전용 HTML 화면만 돌리고(JSON 응답 없음) 이 화면에 쓸
// 엔드포인트가 아직 없어서, 아래 함수는 `pages/Deploy/deploy.mock.ts` 응답을 비동기로 흉내 낸다.
// 실제 백엔드가 준비되면 이 파일 안의 요청 부분만 fetch(...)로 바꾸면 되고, 훅·컴포넌트는 그대로 쓴다.
//
// 예상 엔드포인트 (백엔드 대응 모듈)
//   GET  /api/deployments/:planId                  → fetchDeployOverview
//   POST /api/deployments/:planId/aws-connection    → connectAwsRole        (연결된 IAM 역할 확인)
//   GET  /api/deployments/:planId/approval-request  → fetchApprovalRequest  (deployer.prepare_deployment)
//   POST /api/deployments/:planId/approval          → submitApproval        (deployer.make_approval → gate.evaluate_provision)

import { MOCK_APPROVAL_REQUEST, MOCK_DEPLOY_OVERVIEW } from '../pages/Deploy/deploy.mock'
import type {
  ApprovalRequestData,
  ApprovalSubmitResult,
  AwsConnectionResult,
  DeployOverviewData,
} from '../types/deploy'

const MOCK_LATENCY_MS = 350

export class DeployApiError extends Error {
  code: string

  constructor(message: string, code: string) {
    super(message)
    this.code = code
  }
}

function mockResponse<T>(value: T, ms = MOCK_LATENCY_MS): Promise<T> {
  return new Promise((resolve) => setTimeout(() => resolve(value), ms))
}

export async function fetchDeployOverview(_planId: string): Promise<DeployOverviewData> {
  return mockResponse(MOCK_DEPLOY_OVERVIEW)
}

const IAM_ROLE_ARN_PATTERN = /^arn:aws:iam::\d{12}:role\/.+/

export async function connectAwsRole(_planId: string, arn: string): Promise<AwsConnectionResult> {
  const trimmed = arn.trim()
  if (!trimmed) {
    throw new DeployApiError('ARN을 입력해 주세요.', 'arn_required')
  }
  if (!IAM_ROLE_ARN_PATTERN.test(trimmed)) {
    throw new DeployApiError('올바른 IAM 역할 ARN 형식이 아니에요.', 'arn_invalid')
  }
  return mockResponse({ connected: true, roleArn: trimmed })
}

export async function fetchApprovalRequest(_planId: string): Promise<ApprovalRequestData> {
  return mockResponse(MOCK_APPROVAL_REQUEST)
}

export async function submitApproval(
  _planId: string,
  input: { feeConfirmed: boolean },
): Promise<ApprovalSubmitResult> {
  if (!input.feeConfirmed) {
    throw new DeployApiError('예상 요금 확인이 필요해요.', 'fee_not_confirmed')
  }
  return mockResponse({ verdict: 'allow' })
}
