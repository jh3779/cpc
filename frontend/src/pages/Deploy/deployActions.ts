// AWS 연결 확인·승인 제출을 실제 서버(lib/serverGuardApi.ts)에 호출한다.
// 백엔드 api.py에는 지금 /api/deploy/aws/connect·/api/deploy/approval/submit 엔드포인트가 아직 없어서
// 서버가 404를 돌려줄 수 있다(ApiError로 잡혀 DeployActionError로 바뀐다) — 엔드포인트가 추가되면
// 이 파일은 그대로 맞게 설계해 두었다(요청/응답 모양을 serverGuardApi.ts와 함께 정함).

import { ApiError } from '../../lib/apiClient'
import { connectAwsRole as apiConnectAwsRole, submitDeployApproval } from '../../lib/serverGuardApi'
import type { GateVerdict } from '../../types/deploy'

export class DeployActionError extends Error {}

const IAM_ROLE_ARN_PATTERN = /^arn:aws:iam::\d{12}:role\/.+/

export async function connectAwsRole(planId: string, arn: string): Promise<{ connected: true }> {
  const trimmed = arn.trim()
  if (!trimmed) {
    throw new DeployActionError('ARN을 입력해 주세요.')
  }
  if (!IAM_ROLE_ARN_PATTERN.test(trimmed)) {
    throw new DeployActionError('올바른 IAM 역할 ARN 형식이 아니에요.')
  }
  try {
    await apiConnectAwsRole(planId, trimmed)
    return { connected: true }
  } catch (error) {
    throw error instanceof ApiError ? new DeployActionError(error.message) : error
  }
}

const VERDICT_MAP: Record<string, GateVerdict> = { ALLOW: 'allow', HOLD: 'hold', DENY: 'deny' }

export async function submitApproval(
  planId: string,
  input: { feeConfirmed: boolean },
): Promise<{ verdict: GateVerdict }> {
  if (!input.feeConfirmed) {
    throw new DeployActionError('예상 요금 확인이 필요해요.')
  }
  try {
    const result = await submitDeployApproval(planId, input.feeConfirmed)
    return { verdict: VERDICT_MAP[result.verdict] ?? 'hold' }
  } catch (error) {
    throw error instanceof ApiError ? new DeployActionError(error.message) : error
  }
}
