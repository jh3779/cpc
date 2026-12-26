import { Route, Routes } from 'react-router'
import DeployPage from './pages/Deploy/DeployPage'
import LandingPage from './pages/Landing/LandingPage'
import NotFoundPage from './pages/NotFound/NotFoundPage'
import ProjectsPage from './pages/Projects/ProjectsPage'

// 새 화면의 주소 한 곳. 화면을 만들 때마다 한 줄씩 더한다.
function App() {
  return (
    <Routes>
      <Route index element={<LandingPage />} />
      <Route path="projects" element={<ProjectsPage />} />
      <Route path="projects/:planId/deploy" element={<DeployPage />} />
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

export default App
