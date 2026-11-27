import { createBrowserRouter, RouterProvider } from 'react-router'

import { AuthProvider } from './app/AuthProvider'
import { BackendHealthProvider } from './app/BackendHealthProvider'
import { ToastProvider } from './app/ToastProvider'
import { routes } from './app/routes'

const router = createBrowserRouter(routes)

export function App() {
  return (
    <BackendHealthProvider>
      <AuthProvider>
        <ToastProvider>
          <RouterProvider router={router} />
        </ToastProvider>
      </AuthProvider>
    </BackendHealthProvider>
  )
}
