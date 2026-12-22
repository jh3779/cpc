import Badge from '../../components/Badge/Badge'
import Card from '../../components/Card/Card'
import { usePageTitle } from '../../hooks/usePageTitle'

function PlaceholderPage({ title }: { title: string }) {
  usePageTitle(title)
  return (
    <div className="grid gap-5">
      <h1>{title}</h1>
      <Card title="준비 중이에요" aside={<Badge>준비 중</Badge>}>
        <p className="text-muted">이 화면은 아직 만들고 있어요.</p>
      </Card>
    </div>
  )
}

export default PlaceholderPage
