import { Navigate, Route, Routes } from 'react-router'
import AppLayout from './layouts/AppLayout/AppLayout'
import NotFoundPage from './pages/NotFound/NotFoundPage'
import PlaceholderPage from './pages/Placeholder/PlaceholderPage'
import UiPreviewPage from './pages/UiPreview/UiPreviewPage'

// 화면 주소 한 곳. 화면이 완성될 때마다 PlaceholderPage를 실제 화면으로 바꾼다.
function App() {
  return (
    <Routes>
      <Route index element={<Navigate to="/projects" replace />} />
      <Route element={<AppLayout />}>
        <Route path="projects" element={<PlaceholderPage title="프로젝트" />} />
        <Route path="projects/new" element={<PlaceholderPage title="새 프로젝트" />} />
        <Route path="projects/:projectId">
          <Route index element={<Navigate to="analysis" replace />} />
          <Route path="analysis" element={<PlaceholderPage title="분석" />} />
          <Route path="conditions" element={<PlaceholderPage title="배포 조건" />} />
          <Route path="design" element={<PlaceholderPage title="자원 설계" />} />
          <Route path="deploy" element={<PlaceholderPage title="승인·배포" />} />
          <Route path="operations" element={<PlaceholderPage title="운영" />} />
          <Route path="cleanup" element={<PlaceholderPage title="백업·정리" />} />
        </Route>
        <Route path="members" element={<PlaceholderPage title="팀원" />} />
        <Route path="approvals" element={<PlaceholderPage title="승인 요청" />} />
        <Route path="notifications" element={<PlaceholderPage title="알림" />} />
        <Route path="settings" element={<PlaceholderPage title="팀 설정" />} />
        {import.meta.env.DEV && <Route path="ui" element={<UiPreviewPage />} />}
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  )
}

export default App
