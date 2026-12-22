// 04 운영 화면의 조치 영역(D-089). 대상은 서버(`GET /api/ops/:planId/actions`)가 정한 것만 그린다 — 화면은 대상을 계산하지 않는다.
// 모의(mock) 모드는 서버 조치가 없으므로 화면 이동만 보인다.
import { useEffect, useState } from 'react'
import { fetchOpsActions, OpsApiError, runOpsAction } from '../../../api/ops'
import { useBackendMode } from '../../../hooks/useBackendMode'
import { useStepGuard } from '../../context/stepGuardContext'
import { CLEANUP_OFF_IN_AWS_START } from '../../../lib/stepGuard'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import type { OpsActionResult, OpsActionsData, OpsActionVerb, OpsRetention, OpsTarget } from '../../../types/opsActions'
import './OpsActionPanel.css'

type OpsActionPanelProps = {
  planId?: string
  onNavigate?: (step: StepKey) => void
  refreshKey?: string // 운영 현황을 다시 조회하면 대상도 다시 받는다
}

// 어느 조회에 대한 결과인지 함께 둔다 — 지금 키와 다르면 아직 불러오는 중이다(효과 안에서 「불러오는 중」을 따로 세우지 않는다).
type Loaded = { key: string } & ({ ok: true; data: OpsActionsData } | { ok: false; message: string })

// 마지막 조치의 결과. 성공은 서버가 준 `ok`로만 말한다(거부·결과 불명을 성공처럼 보이지 않는다).
type Notice = { name: string } & ({ result: OpsActionResult } | { error: string })

type VerbText = { title: string; note: string; confirm: string; button: string; irreversible: boolean }

const VERB_TEXT: Record<Exclude<OpsActionVerb, 'retention'>, VerbText> = {
  stop: {
    title: '서버 하나 중지',
    note: '정리 제안의 방치 서버만 보여요. 실행 직전에 서버가 사용 흔적·권한을 다시 확인하고, 확인하지 못하면 중지하지 않아요.',
    confirm: '이 서버를 중지해도 된다는 것을 확인했어요',
    button: '중지 요청',
    irreversible: false,
  },
  start: {
    title: '중지한 서버 다시 시작(되돌리기)',
    note: '이 서버(백엔드)가 중지한 서버만 보여요. 다른 사람이 멈춘 서버는 여기서 켜지 않아요.',
    confirm: '이 서버를 다시 시작해도 된다는 것을 확인했어요',
    button: '다시 시작',
    irreversible: false,
  },
}

// 보존 기간 설정은 되돌릴 수 없다. 기간과 실행 조건(「되돌릴 수 없음」 포함)은 서버가 준 문구를 그대로 보인다 — 화면에 따로 적지 않는다.
function retentionText(retention: OpsRetention): VerbText {
  return {
    title: `로그 그룹 보존 기간 ${retention.days}일 설정`,
    note: retention.summary,
    confirm: '이 로그 그룹의 보존 기간을 정해도 된다는 것을 확인했어요',
    button: '보존 기간 설정',
    irreversible: true,
  }
}

function errorMessage(err: unknown): string {
  return err instanceof OpsApiError ? err.message : '알 수 없는 오류가 발생했어요.'
}

function TargetList({ targets, empty }: { targets: OpsTarget[]; empty: string }) {
  if (targets.length === 0) return <p className="ps-ops-actions-empty">{empty}</p>
  return (
    <ul className="ps-ops-actions-list">
      {targets.map((target) => (
        <li key={target.id}>{target.name}</li>
      ))}
    </ul>
  )
}

function ActionRow({
  target,
  text,
  disabled,
  onRun,
}: {
  target: OpsTarget
  text: VerbText
  disabled: boolean
  onRun: (target: OpsTarget, checked: boolean) => void
}) {
  const [checked, setChecked] = useState(false)
  return (
    <li className="ps-ops-actions-row">
      <span className="ps-ops-actions-row-name">{target.name}</span>
      <label className="ps-ops-actions-check">
        <input type="checkbox" checked={checked} onChange={(event) => setChecked(event.target.checked)} />
        {text.confirm}
      </label>
      <button type="button" className="ps-ops-actions-button" disabled={!checked || disabled} onClick={() => onRun(target, checked)}>
        {text.button}
      </button>
    </li>
  )
}

function ActionSection({
  verb,
  text,
  targets,
  blockedReason,
  busy,
  onRun,
}: {
  verb: OpsActionVerb
  text: VerbText
  targets: OpsTarget[]
  blockedReason: string | null
  busy: boolean
  onRun: (verb: OpsActionVerb, target: OpsTarget, checked: boolean) => void
}) {
  return (
    <>
      <h3 className="ps-ops-actions-subtitle">{text.title}</h3>
      <p className={text.irreversible ? 'ps-ops-actions-irreversible' : 'ps-ops-actions-note'}>{text.note}</p>
      {blockedReason && <p className="ps-ops-actions-error">{blockedReason}</p>}
      {targets.length === 0 ? (
        <p className="ps-ops-actions-empty">지금은 대상이 없어요.</p>
      ) : (
        <ul className="ps-ops-actions-rows">
          {targets.map((target) => (
            <ActionRow
              key={target.id}
              target={target}
              text={text}
              disabled={busy || blockedReason !== null}
              onRun={(t, checked) => onRun(verb, t, checked)}
            />
          ))}
        </ul>
      )}
    </>
  )
}

function NoticeLine({ notice }: { notice: Notice }) {
  if ('error' in notice) return <p className="ps-ops-actions-error">{`${notice.name}: ${notice.error}`}</p>
  const { result } = notice
  return result.ok ? (
    <p className="ps-ops-actions-ok">{`${notice.name}: ${result.status} · ${result.detail}`}</p>
  ) : (
    <p className="ps-ops-actions-error">{`${notice.name}: ${result.status} — ${result.detail} (사유 코드 ${result.code || result.outcome})`}</p>
  )
}

export default function OpsActionPanel({ planId, onNavigate, refreshKey }: OpsActionPanelProps) {
  const backend = useBackendMode()
  const isLive = backend.mode === 'engine' || backend.mode === 'aws'
  const [reloads, setReloads] = useState(0) // 조치 뒤 대상을 다시 받는다
  const requestKey = `${planId ?? ''}|${refreshKey ?? ''}|${reloads}`
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  // 정리 화면으로 가는 조건은 사이드바와 같은 함수(lib/stepGuard)에서 온다. 화면 단독(App 밖)일 때만 모드로 한 번 더 막는다.
  const cleanupBlocked = useStepGuard()('cleanup') ?? (backend.mode === 'aws-start' ? CLEANUP_OFF_IN_AWS_START : null)

  useEffect(() => {
    if (!isLive) return
    let current = true // 화면을 떠났거나 더 새 조회가 시작되면 늦게 온 응답을 버린다
    fetchOpsActions(planId)
      .then((data) => current && setLoaded({ key: requestKey, ok: true, data }))
      .catch((err: unknown) => current && setLoaded({ key: requestKey, ok: false, message: errorMessage(err) }))
    return () => {
      current = false
    }
  }, [isLive, planId, requestKey])

  const latest = loaded?.key === requestKey ? loaded : null
  const data = latest?.ok ? latest.data : null

  async function handleRun(verb: OpsActionVerb, target: OpsTarget, checked: boolean) {
    setBusy(true)
    setNotice(null)
    try {
      setNotice({ name: target.name, result: await runOpsAction(planId, verb, target.id, checked) })
    } catch (err) {
      setNotice({ name: target.name, error: errorMessage(err) })
    } finally {
      setBusy(false)
      setReloads((n) => n + 1)
    }
  }

  return (
    <section className="ps-ops-actions">
      <h2 className="ps-ops-actions-title">정리 검토와 운영 조치</h2>
      {isLive ? (
        <>
          {latest === null && <p className="ps-ops-actions-note">대상을 불러오는 중…</p>}
          {latest?.ok === false && <p className="ps-ops-actions-error">{latest.message}</p>}
          {notice && <NoticeLine notice={notice} />}
          {data && (
            <>
              <p className="ps-ops-actions-note">정리 화면과 같은 규칙으로 고른 정리 후보예요. 삭제는 정리 화면에서 백업·승인을 거쳐요.</p>
              <TargetList targets={data.cleanupCandidates} empty="지금은 정리 후보가 없어요." />
              {data.expiryNotProposed.length > 0 && (
                <>
                  <p className="ps-ops-actions-note">
                    만료(임박) 표시가 있지만 정리 후보에는 없는 자원이에요. 정리는 만료일을 기준으로 고르지 않아서, 정리 화면에 나오지 않을 수 있어요.
                  </p>
                  <TargetList targets={data.expiryNotProposed} empty="" />
                </>
              )}
              <ActionSection
                verb="stop"
                text={VERB_TEXT.stop}
                targets={data.stoppable}
                blockedReason={data.stopBlockedReason}
                busy={busy}
                onRun={handleRun}
              />
              <ActionSection
                verb="start"
                text={VERB_TEXT.start}
                targets={data.restartable}
                blockedReason={data.startBlockedReason}
                busy={busy}
                onRun={handleRun}
              />
              {data.retention && (
                <ActionSection
                  verb="retention"
                  text={retentionText(data.retention)}
                  targets={data.retention.targets}
                  blockedReason={data.retention.blockedReason}
                  busy={busy}
                  onRun={handleRun}
                />
              )}
            </>
          )}
        </>
      ) : (
        <p className="ps-ops-actions-note">
          {backend.mode === 'mock'
            ? '모의 모드에서는 대상 목록 없이 화면만 옮겨요(서버 조치 없음).'
            : backend.mode === 'aws-start'
              ? '실제 배포 모드에서는 운영 조치를 하지 않아요(대상 목록 없음).'
              : '서버 실행 모드를 확인하지 못해 대상과 조치를 보이지 않아요.'}
        </p>
      )}
      <button
        type="button"
        className="ps-ops-actions-button"
        disabled={!onNavigate || cleanupBlocked !== null}
        onClick={() => onNavigate?.('cleanup')}
      >
        정리 검토로 이동
      </button>
      {cleanupBlocked && <p className="ps-ops-actions-note">{cleanupBlocked}</p>}
    </section>
  )
}
