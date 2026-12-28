import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import App from './App'
import { makeQueryClient } from './lib/queryClient'
import { ToastProvider } from './lib/toast'
// Bundled, so the console asks no other server for anything. Licenses: public/licenses/.
import '@fontsource/barlow-condensed/600.css'
import '@fontsource/barlow-condensed/700.css'
import '@fontsource-variable/source-serif-4/opsz.css'
import './styles.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={makeQueryClient()}>
      <ToastProvider>
        {/* Served by the API under /console (see vite.config.ts `base` and app/web.py). */}
        <BrowserRouter basename="/console">
          <App />
        </BrowserRouter>
      </ToastProvider>
    </QueryClientProvider>
  </React.StrictMode>,
)
