import Badge from '../../components/Badge/Badge'
import type { BadgeTone } from '../../components/Badge/Badge'
import Button from '../../components/Button/Button'
import Card from '../../components/Card/Card'
import DataTable from '../../components/DataTable/DataTable'
import type { Column } from '../../components/DataTable/DataTable'
import { usePageTitle } from '../../hooks/usePageTitle'

type Row = { name: string; region: string; tone: BadgeTone; state: string }

const ROWS: Row[] = [
  { name: 'study-api', region: 'AWS · 시드니', tone: 'ok', state: '운영 중' },
  { name: 'spring-store', region: 'AWS · 서울', tone: 'accent', state: '설계 중' },
  { name: 'catalog-api', region: 'AWS · 시드니', tone: 'warn', state: '승인 대기' },
  { name: 'todo-flask', region: 'AWS · 시드니', tone: 'neutral', state: '정리 완료' },
]

const COLUMNS: Column<Row>[] = [
  { key: 'name', header: '프로젝트', cell: (row) => <b>{row.name}</b> },
  { key: 'region', header: '클라우드 · 리전', cell: (row) => row.region },
  { key: 'state', header: '상태', cell: (row) => <Badge tone={row.tone}>{row.state}</Badge> },
  { key: 'action', header: '작업', cell: () => <Button variant="text">열기 ›</Button> },
]

// 공통 컴포넌트를 한눈에 보는 개발용 화면(/new/ui). 배포본에는 주소가 없다.
function UiPreviewPage() {
  usePageTitle('공통 컴포넌트')
  return (
    <div className="grid gap-4">
      <h1>공통 컴포넌트</h1>
      <Card title="버튼">
        <div className="flex flex-wrap items-center gap-2.5">
          <Button variant="primary">새 프로젝트 시작</Button>
          <Button>이전</Button>
          <Button variant="text">자세히 보기</Button>
          <Button variant="primary" disabled>
            진행할 수 없음
          </Button>
        </div>
      </Card>
      <Card title="상태 표시">
        <div className="flex flex-wrap items-center gap-2.5">
          <Badge tone="info">배포됨</Badge>
          <Badge tone="ok">통과</Badge>
          <Badge tone="warn">보류</Badge>
          <Badge tone="danger">거부</Badge>
          <Badge tone="accent">설계 중</Badge>
          <Badge>정리 완료</Badge>
        </div>
      </Card>
      <Card title="표">
        <DataTable caption="프로젝트 예시" columns={COLUMNS} rows={ROWS} rowKey={(row) => row.name} />
      </Card>
      <Card title="빈 표">
        <DataTable caption="빈 예시" columns={COLUMNS} rows={[]} rowKey={(row) => row.name} empty="조건에 맞는 프로젝트가 없어요." />
      </Card>
    </div>
  )
}

export default UiPreviewPage
