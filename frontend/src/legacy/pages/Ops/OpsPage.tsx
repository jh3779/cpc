import { useState } from 'react'
import type { ReactNode } from 'react'
import AppLayout from '../../layouts/AppLayout/AppLayout'
import type { StepKey } from '../../components/Sidebar/Sidebar'
import type { OpsOverviewData } from '../../../types/ops'
import { MOCK_OPS_OVERVIEW } from './ops.mock'
import { useBackendMode } from '../../../hooks/useBackendMode'
import { AWS_START_SCOPE } from '../../../lib/awsStartScope'
import './OpsPage.css'

type OpsPageProps = {
  data?: OpsOverviewData
  headerNote?: string // 기본은 모의 화면의 안내. 서버가 읽은 값을 보일 때는 서버의 모드 표기를 넣는다
  onNavigate?: (step: StepKey) => void
  actionPanel?: ReactNode // 조치 영역(D-089, `OpsActionPanel`) — 이 화면은 자리만 내준다
  toolbar?: ReactNode // 머리말 아래 도구 줄(현재 상태 조회·되돌리기 카드, `OpsPageContainer`) — 역시 자리만 내준다
}

export default function OpsPage({ data = MOCK_OPS_OVERVIEW, headerNote = '화면 구성 시안 · 모든 운영 값은 모의 데이터', onNavigate, actionPanel, toolbar }: OpsPageProps) {
  const [selectedResourceId, setSelectedResourceId] = useState(data.resources[0]?.id)
  const isAwsStart = useBackendMode().mode === 'aws-start' // 실제 배포 모드: 외부 접속 없음 · 정리 화면 없음(D-091)
  const selectedDetail =
    data.resourceDetails.find((detail) => detail.id === selectedResourceId) ?? data.resourceDetails[0]

  return (
    <AppLayout activeStep="ops" completedSteps={['start', 'design', 'deploy']} onSelectStep={onNavigate}>
      <div className="ps-ops-header">
        <div className="ps-ops-header-row">
          <span className="ps-ops-badge" style={{ background: '#cee9fc' }}>
            04 · 운영
          </span>
          <p className="ps-ops-header-note">{headerNote}</p>
        </div>
        <h1 className="ps-ops-title">{isAwsStart ? AWS_START_SCOPE.opsTitle : '팀이 앱을 사용할 수 있는지 확인해요'}</h1>
        <p className="ps-ops-subtitle">{data.summaryLine}</p>
      </div>

      {toolbar}

      <div className="ps-ops-status-row">
        {data.statusCards.map((card) => (
          <div className="ps-ops-status-card" key={card.label}>
            <p className="ps-ops-status-label">{card.label}</p>
            <p className="ps-ops-status-value">{card.value}</p>
            <p className="ps-ops-status-note">{card.note}</p>
          </div>
        ))}
      </div>

      <section className="ps-ops-attention" aria-label="먼저 볼 것">
        <div className="ps-ops-attention-head">
          <h2 className="ps-ops-section-title">먼저 볼 것(주의)</h2>
          <span className="ps-ops-badge ps-ops-attention-count">{data.attention.countLabel}</span>
        </div>
        <p className="ps-ops-attention-note">{data.attention.note}</p>
        {data.attention.entries.map((entry) => (
          <div className="ps-ops-attention-item" key={`${entry.wholeKind ? 'kind' : 'resource'}-${entry.kind}-${entry.id}`}>
            <p className="ps-ops-attention-name">{entry.name}</p>
            <ul className="ps-ops-attention-reasons">
              {entry.reasons.map((reason) => (
                <li key={`${reason.label}-${reason.detail}`}>
                  <span className="ps-ops-badge ps-ops-attention-reason">{reason.label}</span>
                  <span className="ps-ops-attention-detail">{reason.detail}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </section>

      <div className="ps-ops-address-card">
        <div className="ps-ops-address-head">
          <p className="ps-ops-address-title">{isAwsStart ? AWS_START_SCOPE.opsAddressTitle : '팀원용 테스트 주소'}</p>
          <span className="ps-ops-badge" style={{ background: '#f1f9fe' }}>
            {data.testAddress.badgeLabel}
          </span>
        </div>
        <p className="ps-ops-address-url">{data.testAddress.url}</p>
      </div>

      <div className="ps-ops-resources-row">
        <div className="ps-ops-resource-list">
          <h2 className="ps-ops-section-title">자원 목록</h2>
          {data.resources.map((resource) => (
            <button
              key={resource.id}
              type="button"
              className={`ps-ops-resource-item${
                resource.id === selectedResourceId ? ' ps-ops-resource-item--selected' : ''
              }`}
              onClick={() => setSelectedResourceId(resource.id)}
            >
              <p className="ps-ops-resource-name">{resource.name}</p>
              <p className="ps-ops-resource-status">{resource.statusLabel}</p>
            </button>
          ))}
        </div>

        {selectedDetail && (
          <div className="ps-ops-resource-detail">
            <div className="ps-ops-resource-detail-head">
              <p className="ps-ops-resource-detail-title">{selectedDetail.name}</p>
              <span className="ps-ops-badge" style={{ background: '#fff' }}>
                {selectedDetail.statusLabel}
              </span>
            </div>
            {selectedDetail.rows.map((row) => (
              <div className="ps-ops-resource-detail-row" key={row.label}>
                <p className="ps-ops-resource-detail-row-label">{row.label}</p>
                <p className="ps-ops-resource-detail-row-value">{row.value}</p>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="ps-ops-suggestion">
        <div className="ps-ops-suggestion-head">
          <p className="ps-ops-suggestion-title">CPC가 알려드려요</p>
          <span className="ps-ops-badge" style={{ background: '#fff' }}>
            {data.suggestion.badgeLabel}
          </span>
        </div>
        <p className="ps-ops-suggestion-message">{data.suggestion.message}</p>
        <div className="ps-ops-suggestion-actions">
          {data.suggestion.actions.map((action) => (
            <button type="button" className="ps-ops-suggestion-action" key={action.label} disabled>
              {action.label}
            </button>
          ))}
        </div>
      </div>

      {/* 정리 화면으로 가는 버튼은 조치 영역(`OpsActionPanel`)의 「정리 검토로 이동」 하나만 둔다 — 모든 모드에서 그 영역이 그려진다 */}
      {actionPanel}

      <div className="ps-ops-footnote">
        {data.footnoteLines.map((line) => (
          <p key={line}>{line}</p>
        ))}
      </div>
    </AppLayout>
  )
}
