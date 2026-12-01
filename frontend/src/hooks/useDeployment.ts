import { useCallback, useEffect, useState } from 'react'
import {
  connectAwsRole,
  DeployApiError,
  fetchApprovalRequest,
  fetchDeployOverview,
  submitApproval,
} from '../api/deploy'
import type {
  ApprovalRequestData,
  ApprovalSubmitResult,
  AsyncStatus,
  DeployOverviewData,
  DeploySubStep,
} from '../types/deploy'

function messageOf(error: unknown, fallback: string): string {
  return error instanceof DeployApiError ? error.message : fallback
}

/** "03 배포" 화면 전체(배포 전 확인 → AWS 연결 → 승인과 생성)의 상태와 서버 호출을 묶는다.
 * 컴포넌트는 이 훅이 돌려주는 값만 그리고, 실제 API 연동은 `api/deploy.ts` 안에서만 바뀐다. */
export function useDeployment(planId: string) {
  const [subStep, setSubStep] = useState<DeploySubStep>('overview')

  const [overviewData, setOverviewData] = useState<DeployOverviewData | null>(null)
  const [overviewStatus, setOverviewStatus] = useState<AsyncStatus>('loading')

  const [arn, setArn] = useState('')
  const [awsStatus, setAwsStatus] = useState<AsyncStatus>('idle')
  const [awsError, setAwsError] = useState<string | null>(null)

  const [approvalRequestData, setApprovalRequestData] = useState<ApprovalRequestData | null>(null)
  const [approvalRequestStatus, setApprovalRequestStatus] = useState<AsyncStatus>('idle')

  const [feeConfirmed, setFeeConfirmed] = useState(false)
  const [submitStatus, setSubmitStatus] = useState<AsyncStatus>('idle')
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitResult, setSubmitResult] = useState<ApprovalSubmitResult | null>(null)

  useEffect(() => {
    let cancelled = false
    fetchDeployOverview(planId)
      .then((data) => {
        if (cancelled) return
        setOverviewData(data)
        setOverviewStatus('success')
      })
      .catch(() => {
        if (!cancelled) setOverviewStatus('error')
      })
    return () => {
      cancelled = true
    }
  }, [planId])

  const connectAws = useCallback(async () => {
    setAwsStatus('loading')
    setAwsError(null)
    try {
      await connectAwsRole(planId, arn)
      setAwsStatus('success')
    } catch (error) {
      setAwsStatus('error')
      setAwsError(messageOf(error, '연결에 실패했어요.'))
    }
  }, [planId, arn])

  const loadApprovalRequest = useCallback(() => {
    setApprovalRequestStatus('loading')
    fetchApprovalRequest(planId)
      .then((data) => {
        setApprovalRequestData(data)
        setApprovalRequestStatus('success')
      })
      .catch(() => setApprovalRequestStatus('error'))
  }, [planId])

  const goTo = useCallback(
    (step: DeploySubStep) => {
      setSubStep(step)
      if (step === 'approval' && approvalRequestStatus === 'idle') {
        loadApprovalRequest()
      }
    },
    [approvalRequestStatus, loadApprovalRequest],
  )

  const submit = useCallback(async () => {
    setSubmitStatus('loading')
    setSubmitError(null)
    try {
      const result = await submitApproval(planId, { feeConfirmed })
      setSubmitResult(result)
      setSubmitStatus('success')
    } catch (error) {
      setSubmitStatus('error')
      setSubmitError(messageOf(error, '승인에 실패했어요.'))
    }
  }, [planId, feeConfirmed])

  return {
    subStep,
    goTo,
    overview: { data: overviewData, status: overviewStatus },
    aws: {
      arn,
      setArn,
      status: awsStatus,
      error: awsError,
      isConnected: awsStatus === 'success',
      connect: connectAws,
    },
    approvalRequest: { data: approvalRequestData, status: approvalRequestStatus },
    approval: {
      feeConfirmed,
      toggleFeeConfirmed: () => setFeeConfirmed((value) => !value),
      status: submitStatus,
      error: submitError,
      result: submitResult,
      submit,
    },
  }
}
