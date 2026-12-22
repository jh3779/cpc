// AWS 연결 확인·승인 제출을 실제 서버(lib/serverGuardApi.ts)에 호출한다.
// /api/deploy/aws/connect·/api/deploy/approval/submit는 engine·aws-start 모드에서 게이트(gate.py)·생성(provision.py)을
// 실제로 거치고, mock 모드에서만 plan_id별 메모리 상태의 스텁이다 — 요청·응답 모양은 모드와 관계없이 같다.

import { ApiError } from '../../../lib/apiClient'
import { connectAwsRole as apiConnectAwsRole, connectServerRole as apiConnectServerRole, submitDeployApproval } from '../../../lib/serverGuardApi'
import type { ConnectCheck, DeployApprovalAction } from '../../../lib/serverGuardApi'
import type { GateVerdict } from '../../../types/deploy'
import { freshBackendGuard } from '../../../hooks/useBackendMode'
import { MFA_CODE_PATTERN } from '../../../lib/mfaCode'

export class DeployActionError extends Error {}

const IAM_ROLE_ARN_PATTERN = /^arn:aws:iam::\d{12}:role\/.+$/

// 서버가 돌려준 연결 여부를 그대로 쓴다 — 실제 배포 모드에서는 연결 확인(AWS 읽기)에 막힌 항목이 있으면 connected=false다.
export type ConnectResult = { connected: boolean; checks: ConnectCheck[] }

export async function connectAwsRole(planId: string, arn: string): Promise<ConnectResult> {
  const trimmed = arn.trim()
  if (!trimmed) {
    throw new DeployActionError('ARN을 입력해 주세요.')
  }
  if (!IAM_ROLE_ARN_PATTERN.test(trimmed)) {
    throw new DeployActionError('올바른 IAM 역할 ARN 형식이 아니에요.')
  }
  try {
    const result = await apiConnectAwsRole(planId, trimmed)
    return { connected: result.connected === true, checks: result.checks ?? [] }
  } catch (error) {
    throw error instanceof ApiError ? new DeployActionError(error.message) : error
  }
}

export async function connectServerRole(planId: string): Promise<ConnectResult> {
  try {
    const result = await apiConnectServerRole(planId)
    return { connected: result.connected === true, checks: result.checks ?? [] }
  } catch (error) {
    throw error instanceof ApiError ? new DeployActionError(error.message) : error
  }
}

const VERDICT_MAP: Record<string, GateVerdict> = { ALLOW: 'allow', HOLD: 'hold', DENY: 'deny' }

// 게이트 판정(verdict)과 실제 실행 결과(status·created·error)를 따로 들고 온다 — 허용이어도 실행이 계획과 다르게 끝날 수 있다(#218 리뷰).
export type SubmitApprovalResult = { verdict: GateVerdict | null; held: boolean; status: string; created: string[]; error: string | null }

export async function submitApproval(
  planId: string,
  action: DeployApprovalAction,
  input: { digest: string; feeConfirmed: boolean; mfaCode?: string },
): Promise<SubmitApprovalResult> {
  if (action === 'approve') {
    if (!input.digest) {
      throw new DeployActionError('계획 지문이 없어요 — 설계를 다시 준비해 주세요.')
    }
    if (!input.feeConfirmed) {
      throw new DeployActionError('예상 요금 확인이 필요해요.')
    }
    if (input.mfaCode !== undefined && !MFA_CODE_PATTERN.test(input.mfaCode)) {
      throw new DeployActionError('MFA 코드 6자리를 넣어 주세요.')
    }
  }
  try {
    // 승인 직전에 서버 모드를 다시 받아(캐시 아님) 화면 표기와 같을 때만 보내고, 서버도 그 값을 대조한다
    const guard = action === 'approve' ? await freshBackendGuard() : undefined
    const result = await submitDeployApproval(planId, action, input.digest, input.feeConfirmed, guard, action === 'approve' ? input.mfaCode : undefined)
    return {
      verdict: result.verdict ? (VERDICT_MAP[result.verdict] ?? 'hold') : null,
      held: result.held,
      status: result.status,
      created: result.created ?? [],
      error: result.error ?? null,
    }
  } catch (error) {
    throw error instanceof ApiError ? new DeployActionError(error.message) : error
  }
}
