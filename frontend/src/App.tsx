import { createBrowserRouter, RouterProvider } from 'react-router'

import { BackendHealthProvider } from './app/BackendHealthProvider'
import { routes } from './app/routes'

const router = createBrowserRouter(routes)

export function App() {
  return (
    <BackendHealthProvider>
      <RouterProvider router={router} />
    </BackendHealthProvider>
  )
}
