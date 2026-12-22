import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router'
import './styles/global.css'
import App from './App'
import AuthProvider from './components/AuthProvider/AuthProvider'

// 가짜 응답(MSW)은 개발 서버에서만 켠다. 켜지 못해도 화면은 띄운다.
if (import.meta.env.DEV) {
  try {
    const { startMocks } = await import('./mocks/browser')
    await startMocks()
  } catch (error) {
    console.warn('가짜 응답을 켜지 못했어요.', error)
  }
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <App />
      </AuthProvider>
    </BrowserRouter>
  </StrictMode>,
)
