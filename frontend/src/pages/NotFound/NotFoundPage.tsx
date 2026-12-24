import { Link } from 'react-router'

function NotFoundPage() {
  return (
    <main className="grid min-h-dvh place-content-center justify-items-center gap-3 bg-canvas p-6 text-center text-ink">
      <h1 className="text-2xl font-bold">페이지를 찾을 수 없어요</h1>
      <Link to="/" className="text-primary-ink underline">
        처음으로
      </Link>
    </main>
  )
}

export default NotFoundPage
