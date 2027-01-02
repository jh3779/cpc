import { Route, Routes } from 'react-router'
import GuestOnly from './auth/GuestOnly'
import RequireLogin from './auth/RequireLogin'
import DeployFlow from './pages/DeployFlow/DeployFlow'
import PreparePage from './pages/DeployFlow/Prepare/PreparePage'
import LandingPage from './pages/Landing/LandingPage'
import NotFoundPage from './pages/NotFound/NotFoundPage'
import ProjectsPage from './pages/Projects/ProjectsPage'

// 새 화면의 주소 한 곳. 로그인해야 보는 화면은 RequireLogin 안에 한 줄씩 더한다.
function App() {
  return (
    <Routes>
      <Route element={<GuestOnly />}>
        <Route index element={<LandingPage />} />
      </Route>
      <Route element={<RequireLogin />}>
        <Route path="projects" element={<ProjectsPage />} />
        <Route path="new" element={<DeployFlow />}>
          <Route index element={<PreparePage />} />
        </Route>
      </Route>
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

export default App
