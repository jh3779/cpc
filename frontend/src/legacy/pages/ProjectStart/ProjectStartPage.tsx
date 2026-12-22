import { useEffect, useRef, useState } from 'react'
import type { DragEvent, FormEvent } from 'react'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import { analyzeFolder, analyzeGithubRepo, analyzeUploadedFiles, AnalyzeError, toAnalyzeResult } from '../../../api/analyze'
import type { AnalyzeResult } from '../../../api/analyze'
import type { AnalyzeResponse } from '../../../lib/serverGuardApi'
import { readDroppedFolder } from '../../../lib/readDroppedFolder'
import HistoryPanel from '../../components/HistoryPanel/HistoryPanel'
import NextStep from '../../components/NextStep/NextStep'
import GithubPicker from '../../components/GithubPicker/GithubPicker'
import { useBackendMode } from '../../../hooks/useBackendMode'
import { AWS_START_SCOPE } from '../../../lib/awsStartScope'
import './ProjectStartPage.css'

type Tab = 'source' | 'goal'
type SourceType = 'manual' | 'folder' | 'github' | null

const KIND_KO: Record<string, string> = {
  web_app: '웹 앱',
  function: '함수',
  static_site: '정적 사이트',
  unknown: '알 수 없음',
}

const RESOURCE_KIND_KO: Record<string, string> = {
  instance: 'EC2',
  function: '함수',
  role: 'IAM 역할',
  db_instance: 'DB',
  log_group: '로그 저장소',
  volume: '디스크',
}

// 분석이 모른다고 한 것을 「없음」으로 보여 주지 않는다.
function dbLabel(needs: AnalyzeResult['profile']['needs']): string {
  if (needs.db === 'sql') return needs.db_engine === 'unknown' ? 'SQL(종류 확인 못 함)' : needs.db_engine
  if (needs.db === 'nosql') return 'NoSQL'
  return needs.db === 'none' ? '없음' : '확인 못 함'
}

function ProgressTabs({
  activeTab,
  onSelect,
}: {
  activeTab: Tab
  onSelect: (tab: Tab) => void
}) {
  return (
    <div className="ps-progress">
      <button
        type="button"
        className={`ps-progress-tab${activeTab === 'source' ? ' ps-progress-tab--active' : ''}`}
        onClick={() => onSelect('source')}
      >
        <span className="ps-progress-label">소스 선택</span>
        <span className="ps-progress-bar" />
      </button>
      <button
        type="button"
        className={`ps-progress-tab${activeTab === 'goal' ? ' ps-progress-tab--active' : ''}`}
        onClick={() => onSelect('goal')}
      >
        <span className="ps-progress-label">목표 확인</span>
        <span className="ps-progress-bar" />
      </button>
    </div>
  )
}

// 분석 요청 하나. 새 요청·지우기·직접 설명·화면 떠남이 생기면 isCurrent()가 false가 되고 진행 중 요청은 취소된다.
type AnalysisRequest = { signal: AbortSignal; isCurrent: () => boolean }

function SourceSelection({
  analyzeResult,
  sourceType,
  onSelectManual,
  onAnalyzed,
  onClearAnalysis,
  onContinue,
  beginRequest,
}: {
  analyzeResult: AnalyzeResult | null
  sourceType: SourceType
  onSelectManual: () => void
  onAnalyzed: (result: AnalyzeResult, from: 'folder' | 'github') => void
  onClearAnalysis: () => void
  onContinue: () => void
  beginRequest: () => AnalysisRequest
}) {
  const [folderPath, setFolderPath] = useState('')
  const [isAnalyzing, setIsAnalyzing] = useState(false)
  const [analyzeError, setAnalyzeError] = useState<string | null>(null)
  const [isDragOver, setIsDragOver] = useState(false)
  const [githubOpen, setGithubOpen] = useState(sourceType === 'github')
  const [githubError, setGithubError] = useState<string | null>(null)

  async function handleGithubPick(fullName: string) {
    if (isAnalyzing) return
    const req = beginRequest()
    setIsAnalyzing(true)
    setGithubError(null)
    try {
      const result = await analyzeGithubRepo(fullName, req.signal)
      if (req.isCurrent()) onAnalyzed(result, 'github')
    } catch (error) {
      if (req.isCurrent()) setGithubError(error instanceof AnalyzeError ? error.message : '분석에 실패했어요.')
    } finally {
      setIsAnalyzing(false) // 취소된 요청도 끝나면 분석 중 표시를 푼다(같은 화면에서 다시 분석할 수 있게, #227 리뷰) — 결과는 위에서 이미 걸렀다
    }
  }

  async function handleAnalyze(event: FormEvent) {
    event.preventDefault()
    if (!folderPath.trim() || isAnalyzing) return
    const req = beginRequest()
    setIsAnalyzing(true)
    setAnalyzeError(null)
    try {
      const result = await analyzeFolder(folderPath.trim(), req.signal)
      if (req.isCurrent()) onAnalyzed(result, 'folder')
    } catch (error) {
      if (req.isCurrent()) setAnalyzeError(error instanceof AnalyzeError ? error.message : '분석에 실패했어요.')
    } finally {
      setIsAnalyzing(false) // 취소된 요청도 끝나면 분석 중 표시를 푼다(같은 화면에서 다시 분석할 수 있게, #227 리뷰) — 결과는 위에서 이미 걸렀다
    }
  }

  // 폴더를 통째로 드래그해서 놓으면 경로를 몰라도(브라우저가 알려주지 않는다) 바로 분석을 요청한다.
  async function handleDropFolder(event: DragEvent<HTMLFormElement>) {
    event.preventDefault()
    setIsDragOver(false)
    if (isAnalyzing) return
    // 요청 번호를 폴더를 읽기 **전에** 받는다 — 큰 폴더를 읽는 동안 직접 설명·지우기·화면 이동이 오면 그 읽기도 취소된 요청이다(#218 리뷰).
    // (readDroppedFolder는 첫 줄에서 dataTransfer를 동기적으로 읽으므로 이벤트가 끝나기 전에 부른다.)
    const req = beginRequest()
    setIsAnalyzing(true)
    setAnalyzeError(null)
    try {
      const dropped = await readDroppedFolder(event.dataTransfer)
      if (!req.isCurrent()) return
      if (dropped.length === 0) {
        onClearAnalysis()
        setAnalyzeError('놓은 폴더에서 분석할 파일을 찾지 못했어요.')
        return
      }
      const result = await analyzeUploadedFiles(dropped, req.signal)
      if (req.isCurrent()) onAnalyzed(result, 'folder')
    } catch (error) {
      if (req.isCurrent()) setAnalyzeError(error instanceof AnalyzeError ? error.message : '분석에 실패했어요.')
    } finally {
      setIsAnalyzing(false) // 취소된 요청도 끝나면 분석 중 표시를 푼다(같은 화면에서 다시 분석할 수 있게, #227 리뷰) — 결과는 위에서 이미 걸렀다
    }
  }

  return (
    <>
      <div className="ps-card ps-card--source">
        <p className="ps-card-title">프로젝트를 어떻게 알려줄까요?</p>
        <div className="ps-source-options">
          <button
            type="button"
            className={`ps-source-option${githubOpen || sourceType === 'github' ? ' ps-source-option--selected' : ''}`}
            aria-expanded={githubOpen}
            onClick={() => setGithubOpen((open) => !open)}
          >
            <span className="ps-source-option-title">GitHub</span>
            <span className="ps-source-option-sub">
              {sourceType === 'github' && analyzeResult
                ? `${analyzeResult.profile.project} · ${KIND_KO[analyzeResult.profile.kind]}`
                : githubOpen
                  ? '아래에서 저장소를 고르세요'
                  : '저장소로 시작'}
            </span>
          </button>
          <form
            className={`ps-source-option${analyzeResult && sourceType === 'folder' ? ' ps-source-option--selected' : ''}${isDragOver ? ' ps-source-option--drag-over' : ''}`}
            onSubmit={handleAnalyze}
            onDragOver={(event) => {
              event.preventDefault()
              if (!isAnalyzing) setIsDragOver(true)
            }}
            onDragLeave={() => setIsDragOver(false)}
            onDrop={handleDropFolder}
          >
            <span className="ps-source-option-title">폴더 분석</span>
            {analyzeResult && sourceType === 'folder' ? (
              <>
                <span className="ps-source-option-sub">
                  {analyzeResult.profile.project} · {KIND_KO[analyzeResult.profile.kind]}
                </span>
                <button
                  type="button"
                  className="ps-source-file-clear"
                  aria-label="분석 결과 지우기"
                  onClick={(event) => {
                    event.stopPropagation()
                    setFolderPath('')
                    onClearAnalysis()
                  }}
                >
                  ×
                </button>
              </>
            ) : (
              <div className="ps-source-folder-row">
                <input
                  type="text"
                  className="ps-source-folder-input"
                  placeholder="/Users/me/projects/my-app"
                  value={folderPath}
                  onChange={(event) => setFolderPath(event.target.value)}
                />
                <button type="submit" className="ps-source-folder-submit" disabled={isAnalyzing}>
                  {isAnalyzing ? '분석 중…' : '분석'}
                </button>
              </div>
            )}
            {!(analyzeResult && sourceType === 'folder') && (
              <span className="ps-source-option-sub">
                {isDragOver ? '여기에 놓으면 바로 분석해요' : '또는 프로젝트 폴더를 여기로 끌어다 놓으세요'}
              </span>
            )}
            {analyzeError && <span className="ps-source-folder-error">{analyzeError}</span>}
          </form>
          <button
            type="button"
            className="ps-source-option ps-source-option--active"
            onClick={onSelectManual}
          >
            <span className="ps-source-option-title">직접 설명</span>
            <span className="ps-source-option-sub">예시로 목표 확인 →</span>
          </button>
        </div>
        {githubOpen && <GithubPicker busy={isAnalyzing} error={githubError} onPick={handleGithubPick} />}
        <p className="ps-card-note">
          직접 설명은 실제 입력 없이 목표 확인 예시로 이동하는 시연이에요. 폴더 분석은 로컬에서 실행 중인 API
          서버로 실제 분석을 요청해요 — 경로를 입력하거나(`/api/analyze`) 폴더를 끌어다 놓으면(`/api/analyze/upload`)
          둘 다 돼요. 끌어다 놓을 때는 브라우저가 경로를 알려주지 않아 파일 내용을 서버로 보내 분석해요. GitHub는 고른
          저장소의 기본 브랜치를 서버가 받아 같은 방식으로 분석하고 지워요(`/api/analyze/github`).
        </p>
      </div>
      <button
        type="button"
        className="ps-next-collapsed"
        disabled={!analyzeResult}
        onClick={onContinue}
      >
        <span>다음 · 목표 확인</span>
        <span className="ps-next-chevron">⌄</span>
      </button>
      {!analyzeResult && <p className="ps-next-reason">소스를 고르거나 폴더를 분석하면 열려요</p>}
      <p className="ps-footnote">AWS 연결은 배포 전에 확인해요</p>
    </>
  )
}

function GoalConfirmation({
  sourceType,
  analyzeResult,
  onBack,
  onNavigate,
}: {
  sourceType: SourceType
  analyzeResult: AnalyzeResult | null
  onBack: () => void
  onNavigate?: (step: StepKey) => void
}) {
  // 실제 배포 모드에서는 고정 예시·설계서 기한 대신 이 모드가 실제로 하는 범위를 보여 준다(D-091)
  const isAwsStart = useBackendMode().mode === 'aws-start'
  if ((sourceType === 'folder' || sourceType === 'github') && analyzeResult) {
    const { profile, design } = analyzeResult
    return (
      <>
        <div className="ps-source-summary">
          선택한 소스 · {sourceType === 'github' ? 'GitHub 저장소' : '폴더 분석'} · {profile.project}
        </div>
        <div className="ps-card ps-card--goal">
          <p className="ps-card-title">분석 결과를 확인해 주세요</p>
          <div className="ps-goal-fields">
            <div className="ps-goal-field">
              <p className="ps-goal-field-label">프로젝트 종류</p>
              <div className="ps-goal-field-value">{KIND_KO[profile.kind]}</div>
            </div>
            <div className="ps-goal-field">
              <p className="ps-goal-field-label">DB 필요</p>
              <div className="ps-goal-field-value">
                {dbLabel(profile.needs)}
              </div>
            </div>
            <div className="ps-goal-field">
              <p className="ps-goal-field-label">사용 기한</p>
              <div className="ps-goal-field-value">{isAwsStart ? AWS_START_SCOPE.ttl : `${design.ttl_days}일`}</div>
            </div>
          </div>
          <p className="ps-card-note">
            제안 자원: {design.resources.map((r) => RESOURCE_KIND_KO[r.kind] ?? r.kind).join(' · ')} · 접속 방식{' '}
            {design.access}. 규칙 분석기가 제안한 값이며 실제 생성·배포는 아직 하지 않아요.
          </p>
          {isAwsStart && <p className="ps-card-note">{AWS_START_SCOPE.goalNote}</p>}
        </div>
        <NextStep label="다음 · 설계서 보기" onClick={() => onNavigate?.('design')} />
        <button type="button" className="ps-back-button" onClick={onBack}>
          이전
        </button>
        <p className="ps-footnote">AWS 연결은 배포 전에 확인해요</p>
        <p className="ps-footnote">
          이 분석은 실제 로컬 API 서버 호출 결과예요. 자원 생성·배포는 아직 실행하지 않아요.
        </p>
      </>
    )
  }

  return (
    <>
      <div className="ps-source-summary">선택한 소스 · 직접 설명 (예시)</div>
      <div className="ps-card ps-card--goal">
        <p className="ps-card-title">목표를 확인해 주세요</p>
        <div className="ps-goal-fields">
          <div className="ps-goal-field">
            <p className="ps-goal-field-label">목적</p>
            <div className="ps-goal-field-value">{isAwsStart ? AWS_START_SCOPE.purpose : '팀 테스트'}</div>
          </div>
          <div className="ps-goal-field">
            <p className="ps-goal-field-label">기간</p>
            <div className="ps-goal-field-value">{isAwsStart ? AWS_START_SCOPE.ttlShort : '7일'}</div>
          </div>
          <div className="ps-goal-field">
            <p className="ps-goal-field-label">{isAwsStart ? AWS_START_SCOPE.budgetLabel : '희망 예산'}</p>
            <div className="ps-goal-field-value">{isAwsStart ? AWS_START_SCOPE.budgetValue : '$10'}</div>
          </div>
        </div>
        {/* 실제 배포 모드에서는 고정 예시(7일·$10) 대신 이 모드의 실제 범위와 승인된 금액 상한만 보인다(#245 리뷰) */}
        <p className="ps-card-note">
          {isAwsStart ? AWS_START_SCOPE.goalNote : '예시 목표예요. $10은 희망 예산이며 실제 예상 요금은 아직 미산정이에요.'}
        </p>
      </div>
      <NextStep label={isAwsStart ? AWS_START_SCOPE.exampleNext : '다음 · 설계서 예시 보기'} onClick={() => onNavigate?.('design')} />
      <button type="button" className="ps-back-button" onClick={onBack}>
        이전
      </button>
      <p className="ps-footnote">AWS 연결은 배포 전에 확인해요</p>
      <p className="ps-footnote">
        화면 이동을 보여주는 예시이며 실제 입력·저장·서비스 연결은 실행하지 않아요.
      </p>
    </>
  )
}

export default function ProjectStartPage({
  onNavigate,
  onAnalysisChange,
  current,
}: {
  onNavigate?: (step: StepKey) => void
  onAnalysisChange?: (raw: AnalyzeResponse | undefined) => void
  current?: AnalyzeResponse // App이 들고 있는 지금 작업의 분석 — 다시 들어오면 그대로 보여 준다(화면과 승인 대상이 어긋나지 않게, #216 리뷰)
}) {
  const [activeTab, setActiveTab] = useState<Tab>('source')
  const [sourceType, setSourceType] = useState<SourceType>(() => (current ? (current.origin === 'github' ? 'github' : 'folder') : null))
  const [analyzeResult, setAnalyzeResult] = useState<AnalyzeResult | null>(() => (current ? toAnalyzeResult(current) : null))
  const isAwsStart = useBackendMode().mode === 'aws-start' // 머리말 칩도 실제 배포 모드에서는 실제 범위로

  // 진행 중인 분석 요청은 하나뿐이다. 새로 시작·지우기·직접 설명·화면 떠남이면 앞 요청을 취소하고 그 응답은 버린다 —
  // 취소한 프로젝트가 늦게 도착해 다시 승인 대상이 되지 않게(#216 리뷰). 새 분석을 시작하면 앞 계획도 바로 내려놓는다.
  const requestSeq = useRef(0)
  const inflight = useRef<AbortController | null>(null)
  function cancelRequest() {
    requestSeq.current += 1
    inflight.current?.abort()
    inflight.current = null
  }
  function beginRequest(): AnalysisRequest {
    cancelRequest()
    const n = requestSeq.current
    const controller = new AbortController()
    inflight.current = controller
    onAnalysisChange?.(undefined)
    // 앞 결과 표시도 바로 내린다 — 새 분석이 실패해도 옛 폴더가 지금 선택처럼 남아 보이지 않게(#216 리뷰 선택 개선)
    setAnalyzeResult(null)
    setSourceType(null)
    return { signal: controller.signal, isCurrent: () => requestSeq.current === n }
  }
  useEffect(() => cancelRequest, [])

  return (
    <AppLayout activeStep="start" onSelectStep={onNavigate}>
      <div className="ps-header">
        <h1 className="ps-title">프로젝트 시작</h1>
        <div className="ps-summary-chip">{isAwsStart ? AWS_START_SCOPE.chip : '팀 테스트 · 7일 · $10'}</div>
      </div>
      <ProgressTabs activeTab={activeTab} onSelect={setActiveTab} />
      {activeTab === 'source' ? (
        <SourceSelection
          analyzeResult={analyzeResult}
          sourceType={sourceType}
          beginRequest={beginRequest}
          onSelectManual={() => {
            cancelRequest()
            onAnalysisChange?.(undefined)
            setSourceType('manual')
            setActiveTab('goal')
          }}
          onAnalyzed={(result, from) => {
            setSourceType(from)
            setAnalyzeResult(result)
            onAnalysisChange?.(result.raw)
          }}
          onClearAnalysis={() => {
            cancelRequest()
            setSourceType(null)
            setAnalyzeResult(null)
            onAnalysisChange?.(undefined)
          }}
          onContinue={() => setActiveTab('goal')}
        />
      ) : (
        <GoalConfirmation
          sourceType={sourceType}
          analyzeResult={analyzeResult}
          onBack={() => setActiveTab('source')}
          onNavigate={onNavigate}
        />
      )}
      <HistoryPanel refreshKey={analyzeResult} />
    </AppLayout>
  )
}
