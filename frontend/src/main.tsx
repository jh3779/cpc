import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './legacy/App.tsx'
import AuthGate from './legacy/components/AuthGate/AuthGate'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AuthGate>
      <App />
    </AuthGate>
  </StrictMode>,
)
