import { useEffect, useState } from 'react'
import { getHistory } from '../../../lib/serverGuardApi'
import type { HistoryItem, HistoryResponse } from '../../../lib/serverGuardApi'
import './HistoryPanel.css'

const KIND_KO: Record<string, string> = {
  analysis: '분석',
  design: '설계',
  deploy: '배포 승인',
  cleanup_backup: '백업',
  cleanup_approval: '정리 승인',
  cleanup_result: '정리 결과',
}
const MODE_KO: Record<string, string> = { mock: '시안', engine: '가상 환경', aws: '실제 AWS' }

const STATUS_KO: Record<string, string> = {
  web_app: '웹 앱',
  function: '함수',
  static_site: '정적 사이트',
  unknown: '종류 모름',
  rejected: '거부',
  ALLOW: '통과',
  HOLD: '보류',
  DENY: '거부',
  held: '보류',
  pending: '검토 재개',
  approve: '승인',
  hold: '보류',
  resume: '검토 재개',
  idle: '대기',
  loading: '진행 중',
  done: '완료',
  failed: '실패',
}

function summary(item: HistoryItem): string {
  const d = item.detail
  const status = STATUS_KO[item.status] ?? item.status
  // 정리 결과는 자원마다 다르다 — 한 단어로 「확인됨」이라 하지 않고 실제 개수를 센다.
  if (item.kind === 'cleanup_result' && Array.isArray(d.rows)) {
    const rows = d.rows as { status?: string }[]
    return `대상 ${rows.length}개 · 삭제 확인 ${rows.filter((r) => r.status === '삭제 확인 완료').length}개`
  }
  if (item.kind === 'analysis') return [status, ...[d.framework, d.db_engine].filter((v) => v && v !== 'unknown')].join(' · ')
  if (item.kind === 'design' && Array.isArray(d.resources)) return `게이트 ${status} · 자원 ${d.resources.length}개`
  if (item.kind === 'deploy' && Array.isArray(d.created)) return `${status} · 만든 것 ${d.created.length}개`
  return status
}

// 서버가 로컬 SQLite 파일에 남긴 작업 기록을 보여 준다(읽기만). 서버를 다시 켜도 남는다. `refreshKey`가 바뀌면 다시 읽는다.
export default function HistoryPanel({ refreshKey }: { refreshKey?: unknown }) {
  const [history, setHistory] = useState<HistoryResponse | null>(null)

  useEffect(() => {
    let alive = true
    getHistory(10)
      .then((res) => alive && setHistory(res))
      .catch(() => alive && setHistory(null))
    return () => {
      alive = false
    }
  }, [refreshKey])

  if (!history) return null
  return (
    <div className="ps-history">
      <p className="ps-history-title">저장된 작업 기록</p>
      {!history.enabled && <p className="ps-history-note">저장이 꺼져 있어요. 서버를 SERVER_GUARD_WEB_DB(파일 경로)와 함께 켜면 남겨요.</p>}
      {history.error && <p className="ps-history-note ps-history-note--error">{history.error}</p>}
      {history.enabled && history.items.length === 0 && !history.error && <p className="ps-history-note">아직 기록이 없어요.</p>}
      {history.items.map((item) => (
        <div className="ps-history-row" key={item.id}>
          <span>{new Date(item.at).toLocaleString('ko-KR')}</span>
          <span className="ps-history-kind">{KIND_KO[item.kind] ?? item.kind}</span>
          <span className="ps-history-target">{item.project || item.plan_id}</span>
          <span>{summary(item)}</span>
          <span className="ps-history-mode">{MODE_KO[item.mode] ?? item.mode}</span>
        </div>
      ))}
    </div>
  )
}
