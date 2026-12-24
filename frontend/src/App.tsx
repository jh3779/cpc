import { Route, Routes } from 'react-router'
import HomePage from './pages/Home/HomePage'
import NotFoundPage from './pages/NotFound/NotFoundPage'

// 새 화면의 주소 한 곳. 화면을 만들 때마다 한 줄씩 더한다.
function App() {
  return (
    <Routes>
      <Route index element={<HomePage />} />
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

export default App
