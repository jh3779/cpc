import { useEffect, useState } from 'react'
import { ApiError } from '../lib/apiClient'
import { getBackendMode } from '../lib/serverGuardApi'
import type { BackendMode } from '../lib/serverGuardApi'

// 서버에서 모드를 받기 전·받지 못했을 때의 표기. 어느 모드라고도 단정하지 않는다(모의라고 안심시키지도, 실제라고 말하지도 않는다).
export const BACKEND_MODE_UNKNOWN_LABEL = '실행 모드 확인 전 · 실제 AWS·게이트 실행 여부 모름'

export type BackendModeState = {
  mode: BackendMode | null
  label: string
  instance: string | null
  deployEnabled: boolean // 서버가 배포(생성)를 받는가 — 모르면 false(연결·승인 버튼을 막는다)
  deployBlockedReason: string | null
  startRoleName: string | null // 실제 배포 모드의 시작용 역할 이름(계정 번호 없이), 그 밖의 모드는 null
  mfaOnScreen: boolean // 승인·되돌리기 때 MFA 코드를 화면에서 받는가(aws-start). 아니면 서버 터미널이 묻는다
}

const UNKNOWN: BackendModeState = {
  mode: null,
  label: BACKEND_MODE_UNKNOWN_LABEL,
  instance: null,
  deployEnabled: false,
  deployBlockedReason: null,
  startRoleName: null,
  mfaOnScreen: false,
}

// 정리 화면 오른쪽 안내의 모드별 설명. 모드 이름 자체(label)는 서버가 준 것을 쓴다.
export const BACKEND_MODE_NOTE: Record<BackendMode | 'unknown', { title: string; desc: string }> = {
  mock: { title: '화면 흐름을 보는 시안', desc: '실제 AWS 작업은 없어요. 금액과 승인 기록은 예시예요.' },
  engine: {
    title: '가상 환경에서 실제 엔진 실행',
    desc: '실제 게이트·백업 검사·실행기가 가상 환경에서 돌아요. 실제 AWS 작업은 없어요. 비용은 계산하지 않아요.',
  },
  aws: { title: '실제 AWS 작업', desc: '승인하면 시험 태그(env=test) 자원이 실제로 바뀌어요. 비용은 계산하지 않아요.' },
  'aws-start': {
    title: '실제 AWS 배포 모드',
    desc: '이 서버는 배포와 「이번 배포 되돌리기」만 해요. 정리 화면은 쓰지 않아요 — 배포 화면에서 되돌려 주세요.',
  },
  unknown: { title: '실행 모드 확인 전', desc: '서버의 실행 모드를 확인하지 못했어요 — 승인하기 전에 서버 설정을 확인해 주세요.' },
}

// 지금 화면에 보이는 모드. 성공한 응답을 영구히 붙들지 않는다 — 화면이 새로 그려질 때마다 다시 묻고,
// 위험 작업 직전에는 `freshBackendGuard`가 반드시 다시 받아 이 값과 비교한다(#200 자동 리뷰 ②: 서버를 다른 모드로 다시 띄운 뒤의 옛 표기).
let current: BackendModeState = UNKNOWN
let inflight: Promise<BackendModeState> | null = null
const listeners = new Set<(state: BackendModeState) => void>()

function publish(state: BackendModeState) {
  current = state
  listeners.forEach((notify) => notify(state))
}

async function fetchMode(): Promise<BackendModeState> {
  try {
    const r = await getBackendMode()
    return {
      mode: r.mode,
      label: r.label,
      instance: r.instance,
      deployEnabled: r.deploy_enabled === true,
      deployBlockedReason: r.deploy_blocked_reason ?? null,
      startRoleName: r.start_role_name ?? null,
      mfaOnScreen: r.mfa_on_screen === true,
    }
  } catch {
    return UNKNOWN
  }
}

/** 서버의 실행 모드와 그 표기. 화면에 붙을 때마다 다시 묻고, 다른 곳에서 새로 받으면 함께 바뀐다. */
export function useBackendMode(): BackendModeState {
  const [state, setState] = useState<BackendModeState>(current)
  useEffect(() => {
    listeners.add(setState)
    if (!inflight) {
      inflight = fetchMode().then((s) => {
        inflight = null
        publish(s)
        return s
      })
    }
    return () => {
      listeners.delete(setState)
    }
  }, [])
  return state
}

export type BackendGuard = { expected_mode: BackendMode; server_instance: string }

/** 위험 작업(배포 승인·정리 백업·정리 승인) **직전에** 서버 모드를 다시 받는다(캐시 아님).
 * 받지 못했거나, 화면에 보이던 모드·서버 인스턴스와 다르면 요청을 보내지 않고 오류를 낸다(표기는 새 값으로 바뀐다).
 * 맞으면 서버가 다시 대조할 수 있게 그 값을 돌려준다 — 서버도 자기 모드·인스턴스와 다르면 409로 거부한다. */
export async function freshBackendGuard(): Promise<BackendGuard> {
  const shown = current
  const fresh = await fetchMode()
  publish(fresh)
  if (fresh.mode === null || fresh.instance === null) {
    throw new ApiError(0, '서버 실행 모드를 확인하지 못했어요 — 요청을 보내지 않았어요.')
  }
  if (shown.mode !== fresh.mode || shown.instance !== fresh.instance) {
    throw new ApiError(409, `서버 실행 모드가 바뀌었어요(지금: ${fresh.label}) — 바뀐 표기를 확인한 뒤 다시 눌러 주세요.`)
  }
  return { expected_mode: fresh.mode, server_instance: fresh.instance }
}
