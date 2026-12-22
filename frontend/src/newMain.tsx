import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router'
import './styles/global.css'
import App from './App'
import { MocksContext } from './mocks/mocksContext'

// 서버에 아직 없는 API만 가짜 응답으로 채운다. 개발 서버에서만 켜지고, VITE_USE_MOCKS=off로 끌 수 있다.
async function startMocks(): Promise<boolean> {
  if (!import.meta.env.DEV || import.meta.env.VITE_USE_MOCKS === 'off') return false
  try {
    const { startWorker } = await import('./mocks/browser')
    await startWorker()
    return true
  } catch (error) {
    console.warn('가짜 응답을 켜지 못했어요. 서버에 없는 API는 실패로 보여요.', error)
    return false
  }
}

const mocksOn = await startMocks()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <MocksContext.Provider value={mocksOn}>
      <BrowserRouter basename="/new">
        <App />
      </BrowserRouter>
    </MocksContext.Provider>
  </StrictMode>,
)
