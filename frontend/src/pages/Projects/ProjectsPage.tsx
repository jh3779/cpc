import { Link } from 'react-router'

// 프로젝트 홈 자리. 랜딩의 「시작하기」가 오는 곳이며, 홈 화면을 만들면 바꾼다.
function ProjectsPage() {
  return (
    <main className="grid min-h-dvh place-content-center justify-items-center gap-3 p-6 text-center">
      <h1 className="text-2xl font-bold">프로젝트 화면은 준비 중이에요</h1>
      <Link to="/" className="text-primary-ink underline">
        처음으로
      </Link>
    </main>
  )
}

export default ProjectsPage
