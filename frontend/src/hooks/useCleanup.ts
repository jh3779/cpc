import { useCallback, useEffect, useState } from 'react'
import {
  CleanupApiError,
  createCleanupBackup,
  fetchCleanupApproval,
  fetchCleanupPlan,
  fetchCleanupResult,
  fetchCleanupRetryReview,
  submitCleanupApproval,
} from '../api/cleanup'
import type {
  ApprovalAction,
  ApprovalContext,
  CleanupApprovalResponse,
  CleanupPlanResponse,
} from '../api/cleanup'
import type { AsyncStatus, CleanupReReviewData, CleanupResultData, CleanupSubStep } from '../types/cleanup'

function messageOf(error: unknown, fallback: string): string {
  return error instanceof CleanupApiError ? error.message : fallback
}

/** "05 정리" 화면 전체(계획과 백업 → 사람 승인 → 결과 → 실패 항목 재검토·재승인)의 상태와 서버 호출을 묶는다.
 * 컴포넌트는 이 훅이 돌려주는 값만 그리고, 실제 API 연동은 `api/cleanup.ts` 안에서만 바뀐다. */
export function useCleanup(planId: string) {
  const [subStep, setSubStep] = useState<CleanupSubStep>('plan')

  const [planData, setPlanData] = useState<CleanupPlanResponse | null>(null)
  const [planStatus, setPlanStatus] = useState<AsyncStatus>('loading')

  const [backupStatus, setBackupStatus] = useState<AsyncStatus>('idle')
  const [backupError, setBackupError] = useState<string | null>(null)

  const [approvalData, setApprovalData] = useState<CleanupApprovalResponse | null>(null)
  const [approvalStatus, setApprovalStatus] = useState<AsyncStatus>('idle')
  const [approvalContext, setApprovalContext] = useState<ApprovalContext>('initial')
  const [checked, setChecked] = useState(false)

  const [submitStatus, setSubmitStatus] = useState<AsyncStatus>('idle')
  const [submitError, setSubmitError] = useState<string | null>(null)

  const [resultData, setResultData] = useState<CleanupResultData | null>(null)
  const [resultStatus, setResultStatus] = useState<AsyncStatus>('idle')

  const [reReviewData, setReReviewData] = useState<CleanupReReviewData | null>(null)
  const [reReviewStatus, setReReviewStatus] = useState<AsyncStatus>('idle')

  useEffect(() => {
    let cancelled = false
    fetchCleanupPlan(planId)
      .then((data) => {
        if (cancelled) return
        setPlanData(data)
        setPlanStatus('success')
      })
      .catch(() => {
        if (!cancelled) setPlanStatus('error')
      })
    return () => {
      cancelled = true
    }
  }, [planId])

  const loadPlan = useCallback(() => {
    setPlanStatus('loading')
    fetchCleanupPlan(planId)
      .then((data) => {
        setPlanData(data)
        setPlanStatus('success')
      })
      .catch(() => setPlanStatus('error'))
  }, [planId])

  const createBackup = useCallback(async () => {
    setBackupStatus('loading')
    setBackupError(null)
    try {
      const data = await createCleanupBackup(planId)
      setPlanData(data)
      setBackupStatus('idle')
    } catch (error) {
      setBackupStatus('error')
      setBackupError(messageOf(error, '백업 요청에 실패했어요.'))
    }
  }, [planId])

  const loadResult = useCallback(() => {
    setResultStatus('loading')
    fetchCleanupResult(planId)
      .then((data) => {
        setResultData(data)
        setResultStatus('success')
      })
      .catch(() => setResultStatus('error'))
  }, [planId])

  const loadReReview = useCallback(() => {
    setReReviewStatus('loading')
    fetchCleanupRetryReview(planId)
      .then((data) => {
        setReReviewData(data)
        setReReviewStatus('success')
      })
      .catch(() => setReReviewStatus('error'))
  }, [planId])

  const loadApproval = useCallback(
    (context: ApprovalContext) => {
      setApprovalContext(context)
      setApprovalStatus('loading')
      fetchCleanupApproval(planId, context)
        .then((data) => {
          setApprovalData(data)
          setApprovalStatus('success')
        })
        .catch(() => setApprovalStatus('error'))
    },
    [planId],
  )

  const goToPlan = useCallback(() => {
    setSubStep('plan')
    loadPlan()
  }, [loadPlan])

  const goToApproval = useCallback(
    (context: ApprovalContext) => {
      setChecked(false)
      setSubmitStatus('idle')
      setSubmitError(null)
      setSubStep(context === 'retry' ? 'reApproval' : 'approval')
      loadApproval(context)
    },
    [loadApproval],
  )

  const goToResult = useCallback(() => {
    setSubStep('result')
    loadResult()
  }, [loadResult])

  const goToReReview = useCallback(() => {
    setSubStep('reReview')
    loadReReview()
  }, [loadReReview])

  const act = useCallback(
    async (action: ApprovalAction) => {
      setSubmitStatus('loading')
      setSubmitError(null)
      try {
        const data = await submitCleanupApproval(planId, action, approvalContext)
        setApprovalData(data)
        setSubmitStatus('success')
        if (action === 'approve') {
          setSubStep('result')
          loadResult()
        }
      } catch (error) {
        setSubmitStatus('error')
        setSubmitError(messageOf(error, '처리에 실패했어요.'))
      }
    },
    [planId, approvalContext, loadResult],
  )

  return {
    subStep,
    plan: { data: planData, status: planStatus },
    backup: { status: backupStatus, error: backupError, create: createBackup },
    approval: {
      data: approvalData,
      status: approvalStatus,
      context: approvalContext,
      checked,
      toggleChecked: () => setChecked((value) => !value),
      submitStatus,
      submitError,
      approve: () => act('approve'),
      hold: () => act('hold'),
      resume: () => act('resume'),
    },
    result: { data: resultData, status: resultStatus },
    reReview: { data: reReviewData, status: reReviewStatus },
    goToPlan,
    goToApproval,
    goToResult,
    goToReReview,
  }
}
