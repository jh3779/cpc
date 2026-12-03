import { useEffect, useState } from 'react'
import { getBackendMode } from '../lib/serverGuardApi'
import type { BackendMode } from '../lib/serverGuardApi'

// 서버에서 모드를 받기 전·받지 못했을 때의 표기. 어느 모드라고도 단정하지 않는다(모의라고 안심시키지도, 실제라고 말하지도 않는다).
export const BACKEND_MODE_UNKNOWN_LABEL = '실행 모드 확인 전 · 실제 AWS·게이트 실행 여부 모름'

export type BackendModeState = { mode: BackendMode | null; label: string }

// 정리 화면 오른쪽 안내의 모드별 설명. 모드 이름 자체(label)는 서버가 준 것을 쓴다.
export const BACKEND_MODE_NOTE: Record<BackendMode | 'unknown', { title: string; desc: string }> = {
  mock: { title: '화면 흐름을 보는 시안', desc: '실제 AWS 작업은 없어요. 금액과 승인 기록은 예시예요.' },
  engine: {
    title: '가상 환경에서 실제 엔진 실행',
    desc: '실제 게이트·백업 검사·실행기가 가상 환경에서 돌아요. 실제 AWS 작업은 없어요. 비용은 계산하지 않아요.',
  },
  aws: { title: '실제 AWS 작업', desc: '승인하면 시험 태그(env=test) 자원이 실제로 바뀌어요. 비용은 계산하지 않아요.' },
  unknown: { title: '실행 모드 확인 전', desc: '서버의 실행 모드를 확인하지 못했어요 — 승인하기 전에 서버 설정을 확인해 주세요.' },
}

let cached: Promise<BackendModeState> | null = null

function load(): Promise<BackendModeState> {
  if (!cached) {
    cached = getBackendMode()
      .then((r): BackendModeState => ({ mode: r.mode, label: r.label }))
      .catch((): BackendModeState => {
        cached = null // 다음 화면에서 다시 묻는다
        return { mode: null, label: BACKEND_MODE_UNKNOWN_LABEL }
      })
  }
  return cached
}

/** 서버의 실행 모드와 그 표기. 서버가 시작할 때 정한 모드는 바뀌지 않으므로 한 번만 묻고 같이 쓴다. */
export function useBackendMode(): BackendModeState {
  const [state, setState] = useState<BackendModeState>({ mode: null, label: BACKEND_MODE_UNKNOWN_LABEL })
  useEffect(() => {
    let alive = true
    load().then((s) => {
      if (alive) setState(s)
    })
    return () => {
      alive = false
    }
  }, [])
  return state
}
