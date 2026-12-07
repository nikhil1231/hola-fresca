import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { installAccessSessionHandling } from '../api/session.js'
import App from './App.jsx'
import { ToastProvider } from './Toasts.jsx'
import { ErrorBoundary } from './ErrorBoundary.jsx'
import './ocado.css'

installAccessSessionHandling()

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ErrorBoundary><ToastProvider><App /></ToastProvider></ErrorBoundary>
  </StrictMode>,
)
