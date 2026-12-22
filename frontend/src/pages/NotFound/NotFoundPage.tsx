import { ButtonLink } from '../../components/Button/Button'
import Card from '../../components/Card/Card'
import { usePageTitle } from '../../hooks/usePageTitle'
import styles from './NotFoundPage.module.css'

function NotFoundPage() {
  usePageTitle('페이지를 찾을 수 없어요')
  return (
    <Card>
      <div className={styles.body}>
        <h1>페이지를 찾을 수 없어요</h1>
        <p>주소가 바뀌었거나 없는 페이지예요.</p>
        <ButtonLink to="/projects" variant="primary">
          프로젝트로 가기
        </ButtonLink>
      </div>
    </Card>
  )
}

export default NotFoundPage
