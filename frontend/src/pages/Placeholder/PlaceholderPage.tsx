import Badge from '../../components/Badge/Badge'
import Card from '../../components/Card/Card'
import { usePageTitle } from '../../hooks/usePageTitle'
import styles from './PlaceholderPage.module.css'

function PlaceholderPage({ title }: { title: string }) {
  usePageTitle(title)
  return (
    <div className={styles.page}>
      <h1>{title}</h1>
      <Card title="준비 중이에요" aside={<Badge>준비 중</Badge>}>
        <p className={styles.text}>이 화면은 아직 만들고 있어요.</p>
      </Card>
    </div>
  )
}

export default PlaceholderPage
